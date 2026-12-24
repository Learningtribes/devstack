"""VEDA video-pipeline sidecar for one run: config, compose up, platform seeds, status, destroy.

Unlike discovery/xqueue/certs (one container each), VEDA is a compose stack of its own —
mysql, rabbitmq, veda-web, veda-encode, veda-ingest, veda-deliver — mirroring the production
topology (separate database and broker). This module therefore does not `docker run` anything:
it generates the run-scoped compose override, instance config, and LMS compose fragment under
the run's private directory (never mutating the shared veda_repo checkout), drives the
pipeline repo's docker/py313 base stack, brings it up under a run-scoped compose project, seeds the platform side
(edxval default profiles plus the VAL OAuth application and service user), and tears it down
with `compose down -v`.

The lifecycle contract (one container + start_http) does not fit a six-service stack, so
lifecycle.py does not enumerate VEDA: `py313-start`/`py313-stop` leave it alone and the
Makefile's py313-*-veda targets drive this module instead. Host ports are run-scoped
(veda_port..veda_port+3) so a run-attached stack never clashes with the standalone
`veda-py313` compose project.

The platform-side seeds are idempotent and intentionally live here rather than in a platform
bring-up script: they make the sidecar work against a plain py3-master checkout, before the
equivalent platform PRs (edxval profile seed) are merged. When platform `ci/py313/bringup`
grows a seed_veda_val_app.py, this module can delegate to it.
"""
import argparse
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from core import (APP_PYTHON, VEDA_DEFAULT_PORT, VEDA_SERVICES, config_hash, docker_exec, environment,
                  fail, load_config, manage, ownership)

LABEL = 'py313.replay.config'
HEARTBEAT_TIMEOUT = 300
# The pipeline's compose service names: infrastructure keeps its bare name, the pipeline
# roles carry the veda- prefix inside the stack.
COMPOSE_SERVICE_NAMES = {'mysql': 'mysql', 'rabbitmq': 'rabbitmq', 'web': 'veda-web',
                         'encode': 'veda-encode', 'ingest': 'veda-ingest', 'deliver': 'veda-deliver'}
# The pipeline's docker/py313/instance_config.yaml points VAL at the host loopback; on the run
# network the LMS is addressed by its container name.
LMS_URL_PLACEHOLDER = 'http://host.docker.internal:18000'
# Bind mount in the pipeline's docker-compose.lms.yml; replaced with this run's instance_file.
LMS_COMPOSE_INSTANCE_BIND = './instance_config.lms.yaml:/edx/etc/veda/instance_config.yaml:ro'

# static_config.yaml comments audio_mp3 out of s3_proc (production default). Shallow instance merge
# replaces encode_dict entirely, so this block is appended to instance_config.lms.yaml for devstack.
ENCODE_DICT_DEVSTACK_PATCH = """
# Devstack sidecar: enable audio_mp3 for local encode-matrix / Studio parity tests.
encode_dict:
    mobile_override:
        - override
    s3_proc:
        - mobile_low
        - mobile_high
        - audio_mp3
        - desktop_mp4
        - hls
        - desktop_webm
"""

def enabled(config):
    return 'veda_repo' in config


def define(config):
    if not enabled(config):
        fail('This run has no veda_repo; add veda_repo (and optionally veda_port) to enable VEDA')


def worker_repo(config):
    repo = Path(config.get('veda_worker_repo') or (Path(config['veda_repo']).parent / 'edx-video-worker'))
    if not repo.is_dir():
        fail('VEDA worker repository not found (expected beside veda_repo): %s' % repo)
    return repo


def paths(config):
    define(config)
    run = config['run_id']
    port = config.get('veda_port', VEDA_DEFAULT_PORT)
    compose_dir = Path(config['veda_repo']) / 'docker' / 'py313'
    run_private = Path(config['secret_env']).parent
    return {
        'project': run + '-veda',
        'compose_dir': compose_dir,
        'override_file': run_private / 'veda-compose.override.yml',
        'lms_compose_file': run_private / 'veda-compose.lms.yml',
        'instance_file': run_private / 'instance_config.lms.yaml',
        'containers': {service: '%s-veda-%s' % (run, service) for service in VEDA_SERVICES},
        'web_port': port,
    }


def compose_env(config):
    port = paths(config)['web_port']
    env = dict(os.environ)
    env.update({
        'VEDA_LMS_NETWORK': config['network'],
        'PIPELINE_REPO': config['veda_repo'],
        'WORKER_REPO': str(worker_repo(config)),
        # Run-scoped host ports: never collide with the standalone veda-py313 stack
        # (8000/3307/5672/15672) or the run's own 18xxx ports.
        'VEDA_WEB_PORT': str(port),
        'VEDA_MYSQL_PORT': str(port + 1),
        'VEDA_RABBITMQ_PORT': str(port + 2),
        'VEDA_RABBITMQ_MGMT_PORT': str(port + 3),
    })
    return env


def ensure_configs(config):
    """Write the generated files every compose invocation needs (-f files must exist)."""
    write_instance_config(config)
    write_lms_compose(config)
    write_override(config)


def compose_argv(config, *args):
    places = paths(config)
    # ingest/deliver sit behind compose profiles and every lifecycle verb must see them:
    # without the profiles `up` starts a stack that encodes nothing and `down` orphans the
    # two workers.
    return ['docker', 'compose', '-p', places['project'],
            '-f', str(places['compose_dir'] / 'docker-compose.yml'),
            '-f', str(places['lms_compose_file']),
            '-f', str(places['override_file']),
            '--profile', 'ingest', '--profile', 'deliver', *args]


def compose(config, *args):
    result = subprocess.run(compose_argv(config, *args), env=compose_env(config),
                            capture_output=True, text=True)
    if result.returncode:
        sys.stderr.write(result.stdout + result.stderr)
        raise SystemExit('docker compose %s failed (project %s)' % (' '.join(args), paths(config)['project']))
    return result


def val_credentials(config):
    """Read the VAL client credentials from the pipeline's instance config (single source)."""
    source = paths(config)['compose_dir'] / 'instance_config.yaml'
    if not source.is_file():
        fail('No instance_config.yaml in %s; is veda_repo a py3-master checkout?' % source.parent)
    text = source.read_text()
    values = {}
    for key in ('val_client_id', 'val_secret_key', 'val_username', 'val_password'):
        match = re.search(r'^%s:\s*"?([^"\n]+)"?\s*$' % key, text, re.MULTILINE)
        if not match:
            fail('%s missing from %s' % (key, source))
        values[key] = match.group(1)
    return values


def val_app_seed(config):
    credentials = val_credentials(config)
    return """
from django.contrib.auth.models import User, Permission
from oauth2_provider.models import Application
user, created = User.objects.get_or_create(username={username!r}, defaults={{'is_active': True}})
if created:
    user.set_password({password!r})
    user.save()
perms = Permission.objects.filter(content_type__app_label='edxval')
user.user_permissions.add(*perms)
app, _ = Application.objects.update_or_create(
    client_id={client_id!r},
    defaults={{
        'name': 'veda-val',
        'client_secret': {client_secret!r},
        'client_type': Application.CLIENT_CONFIDENTIAL,
        'authorization_grant_type': Application.GRANT_PASSWORD,
        'redirect_uris': '',
    }})
print('val user', user.username, 'edxval perms', perms.count(), 'app', app.client_id)
""".format(username=credentials['val_username'], password=credentials['val_password'],
           client_id=credentials['val_client_id'], client_secret=credentials['val_secret_key'])


def video_uploads_enabled_seed():
    """Empty DB: Studio POST /videos/<course_key> is 404 until both flags are set (DEF-20261223-02)."""
    return """
from openedx.core.djangoapps.video_pipeline.models import VideoUploadsEnabledByDefault
current = VideoUploadsEnabledByDefault.current()
if not (current.enabled and current.enabled_for_all_courses):
    VideoUploadsEnabledByDefault(
        enabled=True, enabled_for_all_courses=True,
    ).save()
    print('VideoUploadsEnabledByDefault seeded enabled=True all_courses=True')
else:
    print(
        'VideoUploadsEnabledByDefault already enabled=',
        current.enabled,
        'all_courses=',
        current.enabled_for_all_courses,
    )
"""


def write_instance_config(config):
    """Generate instance_config.lms.yaml: the pipeline config pointed at this run's LMS and
    at this run's own VEDA containers.

    The bare compose service names (mysql, rabbitmq, veda-web) cannot be used on the shared
    run network: the run's own infrastructure registers the same aliases there (its MySQL
    answers `mysql` with different credentials), so every internal reference is rewritten to
    the run-scoped container names, which Docker DNS resolves on any shared network.
    """
    places = paths(config)
    source = places['compose_dir'] / 'instance_config.yaml'
    original = source.read_text()
    if LMS_URL_PLACEHOLDER not in original:
        fail('instance_config.yaml no longer contains the LMS placeholder %s' % LMS_URL_PLACEHOLDER)
    containers = places['containers']
    replacements = {
        LMS_URL_PLACEHOLDER: 'http://%s:18000' % config['runtime_container'],
        'HOST: mysql': 'HOST: %s' % containers['mysql'],
        'rabbitmq_broker: "rabbitmq"': 'rabbitmq_broker: "%s"' % containers['rabbitmq'],
        'http://veda-web:8000': 'http://%s:8000' % containers['web'],
    }
    body = original
    for old, new in replacements.items():
        body = body.replace(old, new)
    body = body.rstrip() + '\n' + ENCODE_DICT_DEVSTACK_PATCH.lstrip('\n')
    target = places['instance_file']
    if target.exists():
        if target.read_text() != body:
            target.write_text(body)
    else:
        target.write_text(body)
    return target


def write_lms_compose(config):
    """Run-scoped LMS compose fragment: same as the pipeline's docker-compose.lms.yml but the
    instance config bind mount points at this run's private instance_file (absolute path).

    Compose merges volume lists by appending, so we cannot override the pipeline-relative mount
    in veda-compose.override.yml alone; this file replaces -f docker-compose.lms.yml instead.
    """
    places = paths(config)
    source = places['compose_dir'] / 'docker-compose.lms.yml'
    if not source.is_file():
        fail('No docker-compose.lms.yml in %s; is veda_repo a py3-master checkout?' % source.parent)
    original = source.read_text()
    if LMS_COMPOSE_INSTANCE_BIND not in original:
        fail('docker-compose.lms.yml no longer contains %s' % LMS_COMPOSE_INSTANCE_BIND)
    instance_bind = '%s:/edx/etc/veda/instance_config.yaml:ro' % places['instance_file'].resolve()
    body = '# Generated by veda.py for run %s; do not edit.\n' % config['run_id']
    body += original.replace(LMS_COMPOSE_INSTANCE_BIND, instance_bind)
    target = places['lms_compose_file']
    if target.exists():
        if target.read_text() != body:
            target.write_text(body)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    return target


def write_override(config):
    """Run-scoped compose override: container names and the replay ownership label."""
    expected = config_hash(config)
    places = paths(config)
    lines = ['# Generated by veda.py for run %s; do not edit.' % config['run_id'], 'services:']
    for service in VEDA_SERVICES:
        lines += [
            '  %s:' % COMPOSE_SERVICE_NAMES[service],
            '    container_name: %s' % places['containers'][service],
            '    labels:',
            '      %s: "%s"' % (LABEL, expected),
        ]
        if service == 'rabbitmq':
            # Under rootless Podman the image entrypoint writes .erlang.cookie as root, and uid 999 then fails to read it.
            lines += ['    user: "999:999"']
        if service in ('web', 'ingest', 'deliver'):
            # The compose env defaults point at the bare service name; on the shared run
            # network that name resolves to the run's own MySQL. Use this stack's container.
            lines += [
                '    environment:',
                '      MYSQL_HOST: %s' % places['containers']['mysql'],
            ]
    lines += ['volumes:']
    for volume in ('veda_mysql_data', 'veda_encode_work'):
        lines += [
            '  %s:' % volume,
            '    labels:',
            '      %s: "%s"' % (LABEL, expected),
        ]
    body = '\n'.join(lines) + '\n'
    target = places['override_file']
    if target.exists():
        if target.read_text() != body:
            target.write_text(body)
    else:
        target.write_text(body)
    return target


def require_localstack(config):
    """The stack shares the devstack LocalStack; it must already be attached to this run's network."""
    result = subprocess.run(['docker', 'inspect', 'py313.localstack', '--format', '{{json .NetworkSettings.Networks}}'],
                            capture_output=True, text=True)
    if result.returncode or config['network'] not in result.stdout:
        fail('LocalStack is not on this run\'s network. Start it with:\n'
             '  DEVSTACK_NETWORK=%s docker compose -f <devstack>/docker/py313/localstack/docker-compose.yml up -d'
             % config['network'])


def wait_for_heartbeat(config, timeout=HEARTBEAT_TIMEOUT, interval=3, sleep=time.sleep):
    url = 'http://127.0.0.1:%d/heartbeat/' % paths(config)['web_port']
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                if response.status == 200:
                    return 200
        except (urllib.error.URLError, OSError):
            pass
        if time.monotonic() >= deadline:
            return None
        sleep(interval)


def up(config, build=False):
    define(config)
    ownership(config)
    require_localstack(config)
    ensure_configs(config)
    compose(config, 'up', *(['--build'] if build else []), '-d')
    code = wait_for_heartbeat(config)
    if code != 200:
        raise SystemExit('veda-web heartbeat failed on port %d' % paths(config)['web_port'])
    print('PASS veda up: http://127.0.0.1:%d/heartbeat/' % paths(config)['web_port'])


def stop(config):
    define(config)
    ensure_configs(config)
    compose(config, 'stop')
    print('stopped', paths(config)['project'])


def seed(config, *, evidence=False):
    """LMS seeds for the VEDA contract: VAL OAuth application and service user only.

    edxval Profile rows are seeded once in the global schema phase via
    `/startup/seed_edxval_profiles.py` (platform bring-up; see replay_after_install).
    """
    define(config)
    ownership(config)
    payloads = (
        ('seed-veda-val-app', val_app_seed(config)),
        ('seed-video-uploads-enabled', video_uploads_enabled_seed()),
    )
    for label, code in payloads:
        if evidence:
            manage(config, 'lms', label, ['shell', '-c', code])
        else:
            argv = docker_exec(config, APP_PYTHON, 'manage.py', 'lms', 'shell', '-c', code,
                               settings='startup_lms')
            result = subprocess.run(argv, env=environment(config), capture_output=True, text=True)
            if result.returncode:
                sys.stderr.write(result.stdout + result.stderr)
                raise SystemExit('%s failed' % label)
            print(result.stdout.strip())


def schema(config):
    """Replay stage: evidence for the VAL OAuth seed (profiles are seeded earlier in schema)."""
    seed(config, evidence=True)


def services(config):
    """Replay stage: bring the stack up (LocalStack must already be attached)."""
    up(config)


def status(config):
    define(config)
    ensure_configs(config)
    result = subprocess.run(compose_argv(config, 'ps'), env=compose_env(config))
    if result.returncode:
        raise SystemExit('docker compose ps failed')
    code = wait_for_heartbeat(config, timeout=5)
    print('veda-web heartbeat:', 'PASS (200)' if code == 200 else 'FAIL (no answer on port %d)' % paths(config)['web_port'])
    return 0 if code == 200 else 1


def destroy_plan(config):
    """Containers and volumes this run's VEDA project owns, for destroy_run's report."""
    if not enabled(config):
        return [], []
    places = paths(config)
    containers = list(places['containers'].values())
    expected = config_hash(config)
    result = subprocess.run(['docker', 'volume', 'ls', '-q', '--filter', 'label=%s=%s' % (LABEL, expected)],
                            capture_output=True, text=True)
    volumes = [name for name in result.stdout.split()
               if name.startswith(places['project'] + '_')]
    return containers, volumes


def destroy(config):
    """Teardown: compose removes the project's containers, volumes and network in one step."""
    if not enabled(config):
        return
    define(config)
    ensure_configs(config)
    compose(config, 'down', '-v', '--remove-orphans')
    print('removed', paths(config)['project'])


def shell_argv(config):
    define(config)
    return ['docker', 'exec', '-it', '-w', '/edx/app/veda-pipeline',
            paths(config)['containers']['web'], 'bash']


def logs(config):
    define(config)
    ensure_configs(config)
    subprocess.run(compose_argv(config, 'logs', '-f', '--tail=100'), env=compose_env(config))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    commands = parser.add_subparsers(dest='command', required=True)
    up_parser = commands.add_parser('up', help='generate configs and bring the stack up')
    up_parser.add_argument('--build', action='store_true', help='rebuild the images before starting')
    commands.add_parser('stop', help='stop the stack (volumes stay)')
    commands.add_parser('seed', help='seed edxval profiles and the VAL app/user (idempotent)')
    commands.add_parser('status', help='container states and the veda-web heartbeat')
    commands.add_parser('destroy', help='compose down -v: containers, volumes, network')
    commands.add_parser('shell', help='shell in veda-web')
    commands.add_parser('logs', help='follow the stack logs')
    args = parser.parse_args()

    config = load_config(args.config)
    if args.command == 'up':
        up(config, build=args.build)
    elif args.command == 'stop':
        stop(config)
    elif args.command == 'seed':
        seed(config)
    elif args.command == 'status':
        raise SystemExit(status(config))
    elif args.command == 'destroy':
        destroy(config)
    elif args.command == 'shell':
        subprocess.run(shell_argv(config))
    elif args.command == 'logs':
        logs(config)


if __name__ == '__main__':
    main()
