"""Certificates-agent sidecar for one run: create, install, key, check, test, services, restart, shell.

This is the process that turns a queued request into a PDF. The LMS posts a generation request to
XQueue; nothing renders until something pulls from that queue, signs the result and posts the outcome
back to `/update_certificate`. Without it the certificate stays in `generating` forever, which is
exactly the production symptom the pipeline is being upgraded for.

It is a third sidecar, but it differs from the other two in every direction that matters:

  * **It has no database.** Its state is XQueue's queue and the platform's certificate rows, so it
    mounts neither MySQL nor memcached and needs no schema stage.
  * **It publishes a directory rather than merely answering HTTP.** With no bucket available, the
    agent writes the PDF under `CERT_WEB_ROOT` and records a `download_url` that points at it. A
    second process in the same container serves that directory, so the learner's link resolves
    instead of pointing at a dead path.
  * **It needs a signing key.** Production's keyring is not available, so `key()` generates a
    throwaway one at install time. Signing is therefore exercised on every certificate rather than
    switched off, which is the only way the signing path is covered at all.

Everything else follows the established contract: the run label on every resource, one-shot evidence
labels through `core.capture`, and secrets in 0600 files mounted read-only rather than in an argv.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from core import (CERTS_APP_ROOT, CERTS_AUTH_PATH, CERTS_DOWNLOAD_PORT, CERTS_ENV_PATH, CERTS_GPG_DIR,
                  CERTS_LOG_DIR, CERTS_MOUNT, CERTS_PYTHON, CERTS_QUEUE_NAME, CERTS_REQUIREMENTS,
                  CERTS_TEST_REQUIREMENTS, CERTS_VENV, CERTS_WEB_ROOT, capture, certs_auth, certs_enabled,
                  certs_environment, certs_names, certs_url, config_hash, environment, fail, load_config,
                  ownership, require_protected)

LABEL = 'py313.replay.config'
HEALTH_TIMEOUT = 120
SIGNING_UID = 'py313 local certificate (throwaway)'
SIGNING_EMAIL = 'certs@py313.invalid'


def define(config):
    """Validate that the certificates sidecar is enabled for this run, or explain why it is not."""
    if 'certs_repo' not in config:
        fail('This run has no certs_repo; add certs_repo and certs_image to enable the agent')


def paths(config):
    names = certs_names(config)
    private = Path(config['secret_env']).parent
    return {'container': names['container'], 'volume': names['volume'],
            'env_file': private / 'certs-env.json', 'auth_file': private / 'certs-auth.json'}


def write_json_file(target, payload):
    """Write a 0600 file, idempotent so a retry reuses the same bytes instead of failing."""
    body = json.dumps(payload, indent=2, sort_keys=True) + '\n'
    if target.exists():
        if require_protected(target).read_text() != body:
            target.chmod(0o600)
            target.write_text(body)
        return target
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        stream.write(body)
    return require_protected(target)


def write_settings(config):
    """Materialise env.json and auth.json beside the run's other secrets."""
    places = paths(config)
    write_json_file(places['env_file'], certs_environment(config))
    write_json_file(places['auth_file'], certs_auth(config))
    return places


def exec_argv(config, *args, detached=False):
    """docker exec with the image's own environment, so PATH and HOME match the Dockerfile."""
    ownership(config)
    return ['docker', 'exec', *(['-d'] if detached else []), '-w', CERTS_MOUNT,
            paths(config)['container'], *args]


def create(config):
    """Create the certificates data volume and its container inside this run's network."""
    define(config)
    places = write_settings(config)
    expected = config_hash(config)
    capture(config, 'create-certs-volume',
            ['docker', 'volume', 'create', '--label', LABEL + '=' + expected, places['volume']])
    labels = json.loads(subprocess.check_output(
        ['docker', 'volume', 'inspect', '--format', '{{json .Labels}}', places['volume']], text=True))
    if labels.get(LABEL) != expected:
        fail('Certificates volume ownership mismatch')
    capture(config, 'create-certs', [
        'docker', 'run', '-d', '--name', places['container'], '--label', LABEL + '=' + expected,
        '--network', config['network'],
        '-p', '127.0.0.1:%d:%d' % (config['certs_port'], CERTS_DOWNLOAD_PORT),
        '--mount', 'type=volume,src=%s,dst=%s' % (places['volume'], CERTS_APP_ROOT),
        '--mount', 'type=bind,src=%s,dst=%s' % (config['certs_repo'], CERTS_MOUNT),
        # settings.py reads both from ENV_ROOT (= the app root), never from a variable.
        '--mount', 'type=bind,src=%s,dst=%s,readonly' % (places['env_file'], CERTS_ENV_PATH),
        '--mount', 'type=bind,src=%s,dst=%s,readonly' % (places['auth_file'], CERTS_AUTH_PATH),
        config['certs_image'], 'sleep', 'infinity'])


def install(config):
    """Build the isolated venv, sync the pinned requirements and make the writable directories."""
    define(config)
    # The app root is a volume, so it starts empty and hides the image's own directories. settings.py
    # installs a file handler there at import time, before any command can report a failure.
    capture(config, 'install-certs-dirs', exec_argv(
        config, 'sh', '-c', 'mkdir -p %s %s %s %s && chmod 0700 %s'
        % (CERTS_LOG_DIR, CERTS_GPG_DIR, CERTS_WEB_ROOT, '/var/tmp/certificates', CERTS_GPG_DIR)))
    capture(config, 'install-certs-venv', exec_argv(
        config, 'sh', '-c',
        'test -x %s || uv venv --python /usr/local/bin/python3.13 %s' % (CERTS_PYTHON, CERTS_VENV)))
    capture(config, 'install-certs-deps', exec_argv(
        config, 'uv', 'pip', 'install', '--python', CERTS_PYTHON, '-r',
        CERTS_MOUNT + '/' + CERTS_REQUIREMENTS))
    capture(config, 'install-certs-check', exec_argv(
        config, 'uv', 'pip', 'check', '--python', CERTS_PYTHON))


def secret_fingerprint(config):
    """The fingerprint of the first secret key in the keyring, or '' when there is none.

    Parsed here rather than with `awk` inside the container: the colon listing is stable, and the
    image carries no guarantee about which text tools exist.
    """
    listing = subprocess.run(
        exec_argv(config, 'gpg', '--homedir', CERTS_GPG_DIR, '--batch', '--list-secret-keys',
                  '--with-colons'),
        capture_output=True, text=True, env=environment(config))
    for line in listing.stdout.splitlines():
        if line.startswith('fpr:'):
            return line.split(':')[9]
    return ''


def key(config):
    """Create a throwaway signing key if the keyring is empty, and record the key id it produced.

    Production's keyring is not available, and signing cannot be left off without losing coverage of
    the one path every certificate takes. The key id is written into env.json so `gen_cert` uses it.
    Idempotent: an existing secret key is reused, which keeps previously issued signatures verifiable.
    """
    define(config)
    fingerprint = secret_fingerprint(config)
    if fingerprint:
        print('certs signing key already present')
    else:
        capture(config, 'create-certs-signing-key', exec_argv(
            config, 'sh', '-c',
            'gpg --homedir %s --batch --pinentry-mode loopback --passphrase "" '
            '--quick-generate-key "%s <%s>" rsa2048 sign 10y' % (CERTS_GPG_DIR, SIGNING_UID, SIGNING_EMAIL)))
        fingerprint = secret_fingerprint(config)
        if not fingerprint:
            fail('The signing key was created but no fingerprint could be read back')
    write_json_file(paths(config)['env_file'], dict(certs_environment(config), CERT_KEY_ID=fingerprint))
    print('certs signing key id', fingerprint)


def check(config, *, evidence=False):
    """Import the agent on this interpreter with this settings module; a syntax error shows up here."""
    define(config)
    probe = ("import settings, gen_cert, certificate_agent\n"
             "print('settings module OK; QUEUE_NAME=%s S3_UPLOAD=%s COPY_TO_WEB_ROOT=%s' % ("
             "settings.QUEUE_NAME, settings.S3_UPLOAD, settings.COPY_TO_WEB_ROOT))\n")
    argv = exec_argv(config, CERTS_PYTHON, '-c', probe)
    if evidence:
        capture(config, 'check-certs', argv)
        return
    result = subprocess.run(argv, capture_output=True, text=True, env=environment(config))
    sys.stdout.write(result.stdout + result.stderr)
    if result.returncode:
        fail('Certificates agent import check failed')


def test(config, selectors=(), *, label='test-certs', evidence=True):
    """Run the agent's pytest suite inside the container, from the isolated venv."""
    define(config)
    capture(config, 'install-certs-test-deps', exec_argv(
        config, 'uv', 'pip', 'install', '--python', CERTS_PYTHON, '-r',
        CERTS_MOUNT + '/' + CERTS_TEST_REQUIREMENTS))
    argv = exec_argv(config, CERTS_PYTHON, '-m', 'pytest', '-p', 'no:cacheprovider', *selectors)
    if evidence:
        capture(config, label, argv)
        return
    result = subprocess.run(argv, capture_output=True, text=True, env=environment(config))
    sys.stdout.write(result.stdout + result.stderr)
    if result.returncode:
        fail('Certificates agent test suite failed')


def start_download_server(config):
    """Serve CERT_WEB_ROOT, so the `download_url` a certificate records actually resolves.

    The agent writes the document; something has to answer for it. A static server is enough here and
    keeps the harness out of the application: production puts nginx in front of the same directory.
    """
    if http_status(certs_url(config) + '/') is not None:
        return
    command = ('umask 022; mkdir -p %s; cd %s && exec %s -m http.server %d --bind 0.0.0.0 '
               '>> %s/download-server.log 2>&1'
               % (CERTS_WEB_ROOT, CERTS_WEB_ROOT, CERTS_PYTHON, CERTS_DOWNLOAD_PORT, CERTS_LOG_DIR))
    subprocess.run(['docker', 'exec', '-d', paths(config)['container'], 'sh', '-c', command],
                   check=True, env=environment(config))


def start_agent(config):
    """Dispatch the pull loop once, detaching it from the exec that started it."""
    running = exec_argv(config, 'sh', '-c', "pgrep -f certificate_agent.py >/dev/null && echo running")
    if subprocess.run(running, capture_output=True, text=True,
                      env=environment(config)).stdout.strip() == 'running':
        return
    command = 'exec %s certificate_agent.py >> %s/certificate_agent.log 2>&1' % (
        CERTS_PYTHON, CERTS_LOG_DIR)
    subprocess.run(exec_argv(config, 'sh', '-c', command, detached=True),
                   check=True, stdout=subprocess.DEVNULL, env=environment(config))


def http_status(url, timeout=5):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (urllib.error.URLError, OSError):
        return None


def wait_for_download_server(config, timeout=HEALTH_TIMEOUT, interval=2, sleep=time.sleep,
                             clock=time.monotonic):
    deadline = clock() + timeout
    while True:
        code = http_status(certs_url(config) + '/')
        if code == 200 or clock() >= deadline:
            if code != 200:
                fail('The certificate download server did not answer within %ds (last: %s)' % (timeout, code))
            return code
        sleep(interval)


def services(config):
    """Start the download server and the agent loop; this is the last certificates stage."""
    define(config)
    start_download_server(config)
    wait_for_download_server(config)
    start_agent(config)
    print('PASS certs services', config['run_id'], certs_url(config) + '/', 'queue=' + CERTS_QUEUE_NAME)


def restart(config):
    """Restart the container and re-dispatch both processes after code changes."""
    define(config)
    ownership(config)
    write_settings(config)
    subprocess.run(['docker', 'restart', paths(config)['container']], check=True,
                   stdout=subprocess.DEVNULL)
    return services(config)


def status(config):
    """Read-only row describing the container, plus whether the agent loop is alive."""
    define(config)
    places = paths(config)
    result = subprocess.run(['docker', 'inspect', '--type', 'container', '--format',
                             '{"state":{{json .State.Status}},"ports":{{json .NetworkSettings.Ports}}}',
                             places['container']], capture_output=True, text=True)
    if result.returncode:
        return {'name': places['container'], 'state': 'absent', 'ports': ''}, None
    info = json.loads(result.stdout)
    published = ', '.join(sorted('%s:%s->%s' % (binding['HostIp'], binding['HostPort'], port)
                                 for port, bindings in (info['ports'] or {}).items()
                                 for binding in bindings or []))
    alive = subprocess.run(
        exec_argv(config, 'sh', '-c', 'pgrep -f certificate_agent.py >/dev/null && echo yes || echo no'),
        capture_output=True, text=True, env=environment(config)).stdout.strip()
    return {'name': places['container'], 'state': info['state'], 'ports': published,
            'agent': alive or 'unknown'}, http_status(certs_url(config) + '/')


def destroy_plan(config):
    """Resources this run owns for the certificates agent, for destroy_run.py to consider."""
    if not certs_enabled(config):
        return [], []
    places = paths(config)
    return [places['container']], [places['volume']]


def shell_argv(config):
    """Interactive shell in the agent container; leaves no evidence, like the other sidecars."""
    define(config)
    ownership(config)
    return ['docker', 'exec', '-it', '-w', CERTS_MOUNT, '-e', 'TERM', paths(config)['container'],
            'bash', '-c', 'echo "=== certs py313 shell (%s) ==="; exec bash' % CERTS_APP_ROOT]


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('phase', choices=['create', 'install', 'key', 'check', 'test', 'services',
                                          'restart', 'status'])
    parser.add_argument('selectors', nargs='*', help='pytest selectors, for the test phase only')
    args = parser.parse_args()
    config = load_config(args.config)
    if args.phase == 'create':
        create(config)
    elif args.phase == 'install':
        install(config)
    elif args.phase == 'key':
        key(config)
    elif args.phase == 'check':
        check(config)
    elif args.phase == 'test':
        test(config, tuple(args.selectors))
    elif args.phase == 'services':
        services(config)
    elif args.phase == 'restart':
        restart(config)
    elif args.phase == 'status':
        state, code = status(config)
        print('certs', config['run_id'], state['name'], state['state'], state['ports'],
              'agent=' + state['agent'], 'downloads=' + str(code))


if __name__ == '__main__':
    main()
