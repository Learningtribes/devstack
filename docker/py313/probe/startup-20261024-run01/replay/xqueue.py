"""XQueue sidecar for one run: create, install, schema, services, restart, destroy, shell.

XQueue is the HTTP front end the LMS posts certificate generation requests to, so the
certificates pipeline cannot be exercised end to end without it. Like the discovery
sidecar, it reuses this run's MySQL (one database inside the shared server) and adds a
single container:

  * every resource it creates carries the run's `py313.replay.config` label and the run_id
    prefix, so `destroy_run.py` removes exactly what this run owns and nothing else;
  * every mutation is captured as evidence through `core.capture`, which refuses to repeat
    a label, so `create`/`install`/`schema`/`services` are one-shot like the Platform
    stages;
  * secrets never enter a docker argv: the container environment is written to a 0600 file
    that is mounted read-only and sourced by the entrypoint (`core.XQUEUE_ENV_MOUNT`).

What differs from discovery, and why:

  * No cache. `xqueue/settings.py` defines no `CACHES`, so the sidecar does not mount
    memcached; adding one would be a container that nothing talks to.
  * No seed stage. Discovery needs `django_site` and an OAuth2 client to call the LMS;
    XQueue authenticates its callers with HTTP basic auth against its own `auth_user`, so
    the equivalent stage is `manage.py update_users`.
  * Health is `/xqueue/status/`, which returns 200 with the body `OK` — XQueue has no
    `/health/` endpoint and adding one would mean changing the application for the harness.
"""
import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from core import (XQUEUE_ALIAS, XQUEUE_APP_ROOT, XQUEUE_ENV_MOUNT, XQUEUE_LOCK,
                  XQUEUE_LOG_DIR, XQUEUE_MOUNT, XQUEUE_PYTHON, XQUEUE_RUNSERVER_PORT, XQUEUE_SETTINGS,
                  XQUEUE_TEST_LOCK,
                  XQUEUE_TEST_SETTINGS, XQUEUE_VENV,
                  capture, config_hash, environment, fail, load_config, ownership, require_protected,
                  secret_values, xqueue_django_users, xqueue_enabled, xqueue_environment, xqueue_names,
                  xqueue_test_database, xqueue_url)

LABEL = 'py313.replay.config'
RUNSERVER_PORT = XQUEUE_RUNSERVER_PORT
HEALTH_PATH = '/xqueue/status/'
HEALTH_TIMEOUT = 180


def define(config):
    """Validate that the XQueue sidecar is enabled for this run, or explain why it is not."""
    if 'xqueue_repo' not in config:
        fail('This run has no xqueue_repo; add xqueue_repo and xqueue_image to enable XQueue')


def paths(config):
    names = xqueue_names(config)
    return {'container': names['container'], 'volume': names['volume'],
            'database': names['database'],
            'env_file': Path(config['secret_env']).parent / 'xqueue.env'}


def write_env_file(config):
    """Write the container environment to a 0600 file; idempotent so retries reuse the same bytes."""
    target = paths(config)['env_file']
    # Sourced by `sh`, so every value is quoted: a space, `$`, `;` or quote has to stay data.
    body = ''.join('%s=%s\n' % (key, shlex.quote(value))
                   for key, value in sorted(xqueue_environment(config).items()))
    if target.exists():
        if require_protected(target).read_text() != body:
            target.chmod(0o600)
            target.write_text(body)
        return target
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as stream:
        stream.write(body)
    return require_protected(target)


def exec_argv(config, *args, detached=False):
    """docker exec that sources the mounted env file, so no secret value appears in an argv."""
    ownership(config)
    source = 'set -a; . ' + XQUEUE_ENV_MOUNT + '; set +a; exec "$@"'
    return ['docker', 'exec', *(['-d'] if detached else []), '-w', XQUEUE_MOUNT,
            paths(config)['container'], 'sh', '-c', source, 'sh', *args]


def create(config):
    """Create the XQueue data volume and runtime container inside this run's network."""
    define(config)
    places = paths(config)
    expected = config_hash(config)
    capture(config, 'create-xqueue-volume',
            ['docker', 'volume', 'create', '--label', LABEL + '=' + expected, places['volume']])
    labels = json.loads(subprocess.check_output(
        ['docker', 'volume', 'inspect', '--format', '{{json .Labels}}', places['volume']], text=True))
    if labels.get(LABEL) != expected:
        fail('XQueue volume ownership mismatch')
    write_env_file(config)
    capture(config, 'create-xqueue', [
        'docker', 'run', '-d', '--name', places['container'], '--label', LABEL + '=' + expected,
        '--network', config['network'],
        # The LMS addresses XQueue by this alias. Upstream devstack used the container name
        # `xqueue`; keeping the alias means an LMS pointed at the old devstack needs no change.
        '--network-alias', XQUEUE_ALIAS,
        '-p', '127.0.0.1:%d:%d' % (config['xqueue_port'], RUNSERVER_PORT),
        '--mount', 'type=volume,src=%s,dst=%s' % (places['volume'], XQUEUE_APP_ROOT),
        '--mount', 'type=bind,src=%s,dst=%s' % (config['xqueue_repo'], XQUEUE_MOUNT),
        '--mount', 'type=bind,src=%s,dst=%s,readonly' % (places['env_file'], XQUEUE_ENV_MOUNT),
        config['xqueue_image'], 'sleep', 'infinity'])


def install(config):
    """Build the isolated venv and sync the locked dependency set into it."""
    define(config)
    # The app root is a volume, so it starts empty and hides the image's own log directory.
    # settings.py configures a rotating file handler there at import time, before any command
    # runs, so the directory has to exist first or every entry point dies.
    capture(config, 'install-xqueue-log-dir', exec_argv(config, 'mkdir', '-p', XQUEUE_LOG_DIR))
    capture(config, 'install-xqueue-venv', exec_argv(
        config, 'sh', '-c',
        'test -x %s || uv venv --python /usr/local/bin/python3.13 %s' % (XQUEUE_PYTHON, XQUEUE_VENV)))
    # `sync`, not `install`: the lock is the definition of this environment and `install` only
    # adds, so a lock that dropped a package would leave the venv describing something else.
    capture(config, 'install-xqueue-deps', exec_argv(
        config, 'uv', 'pip', 'sync', '--python', XQUEUE_PYTHON, XQUEUE_MOUNT + '/' + XQUEUE_LOCK))
    capture(config, 'install-xqueue-check', exec_argv(
        config, 'uv', 'pip', 'check', '--python', XQUEUE_PYTHON))


def provision_database(config):
    """Create this run's XQueue database in the shared MySQL and grant the application user.

    Runs inside the MySQL container so `$MYSQL_ROOT_PASSWORD` comes from that container's own
    environment and the password never appears in an argv. The SQL goes over stdin instead of
    `-e '...'` so the quoted account name cannot terminate a shell argument. Idempotent.
    """
    define(config)
    database = paths(config)['database']
    if not re.fullmatch(r'[a-z][a-z0-9_]{2,100}', database):
        fail('Refusing unsafe database name')
    test_database = xqueue_test_database(config)
    sql = ("CREATE DATABASE IF NOT EXISTS `{db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
           "CREATE DATABASE IF NOT EXISTS `{test}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
           "GRANT ALL PRIVILEGES ON `{db}`.* TO 'edxapp'@'%';\n"
           "GRANT ALL PRIVILEGES ON `{test}`.* TO 'edxapp'@'%';\n"
           "FLUSH PRIVILEGES;\n").format(db=database, test=test_database)
    result = subprocess.run(['docker', 'exec', '-i', config['services']['mysql']['container'],
                             'sh', '-c', 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD"'],
                            input=sql, capture_output=True, text=True, env=environment(config))
    if result.returncode:
        sys.stderr.write(result.stdout + result.stderr)
        fail('Failed to provision the XQueue database')


def update_users(config, *, evidence=False):
    """Create the Django account the LMS authenticates as.

    `update_users` reads `settings.USERS`, which arrives through the mounted env file. Re-running
    is safe: the command calls `set_password` on the existing row.
    """
    define(config)
    argv = exec_argv(config, XQUEUE_PYTHON, 'manage.py', 'update_users')
    if evidence:
        capture(config, 'xqueue-update-users', argv)
        return
    result = subprocess.run(argv, capture_output=True, text=True, env=environment(config))
    sys.stdout.write(result.stdout + result.stderr)
    if result.returncode:
        fail('XQueue update_users failed')


def schema(config):
    """Provision the database, apply migrations, create the account and run Django's checks."""
    define(config)
    provision_database(config)
    capture(config, 'schema-xqueue', exec_argv(config, XQUEUE_PYTHON, 'manage.py', 'migrate', '--noinput'))
    update_users(config, evidence=True)
    check(config, evidence=True)


def migrate(config):
    """Re-apply migrations; no evidence, so `update-db` stays repeatable."""
    define(config)
    provision_database(config)
    result = subprocess.run(exec_argv(config, XQUEUE_PYTHON, 'manage.py', 'migrate', '--noinput'),
                            capture_output=True, text=True, env=environment(config))
    sys.stdout.write(result.stdout + result.stderr)
    if result.returncode:
        fail('XQueue migrate failed')
    update_users(config)
    check(config)


def check(config, *, evidence=False):
    """Run Django's system checks: a successful `migrate` does not imply a sound configuration."""
    define(config)
    argv = exec_argv(config, XQUEUE_PYTHON, 'manage.py', 'check')
    if evidence:
        capture(config, 'check-xqueue', argv)
        return
    result = subprocess.run(argv, capture_output=True, text=True, env=environment(config))
    sys.stdout.write(result.stdout + result.stderr)
    if result.returncode:
        fail('XQueue system check failed')


def test(config, selectors=(), *, label='test-xqueue', evidence=True):
    """Run XQueue's pytest suite against this run's MySQL, in a dedicated granted database.

    `test.txt` is synced over the runtime lock because a test run needs pytest, and the suite
    runs from the isolated venv rather than the image's global site-packages. `DB_TEST_NAME`
    pins the database explicitly: Django's runner would otherwise create `test_<name>`, which
    the application user is not granted (it holds no global CREATE).
    """
    define(config)
    database = xqueue_test_database(config)
    capture(config, 'install-xqueue-test-deps', exec_argv(
        config, 'uv', 'pip', 'install', '--python', XQUEUE_PYTHON, '-r', XQUEUE_MOUNT + '/' + XQUEUE_TEST_LOCK))
    overrides = {
        'DB_HOST': config['services']['mysql']['container'],
        'DB_PORT': '3306',
        'DB_USER': 'edxapp',
        'DB_PASSWORD': secret_values(config).get('BRINGUP_MYSQL_PASSWORD', ''),
        'DB_NAME': database,
        'DB_TEST_NAME': database,
    }
    assignment = ' '.join('%s=%s' % (key, shlex.quote(value)) for key, value in sorted(overrides.items()))
    command = ('set -a; . %s; set +a; export %s; exec "$@"' % (XQUEUE_ENV_MOUNT, assignment))
    argv = exec_argv(config, 'sh', '-c', command, 'sh',
                     XQUEUE_PYTHON, '-m', 'pytest', '-p', 'no:cacheprovider',
                     '--ds=' + XQUEUE_TEST_SETTINGS, *selectors)
    if evidence:
        capture(config, label, argv)
        return
    result = subprocess.run(argv, capture_output=True, text=True, env=environment(config))
    sys.stdout.write(result.stdout + result.stderr)
    if result.returncode:
        fail('XQueue test suite failed')


def start_http(config):
    """Dispatch the XQueue runserver and wait for `/xqueue/status/`, mirroring start_http.py.

    A healthy server is left alone: a second `runserver` could not bind port 8000 and would only
    leave an extra failing process behind. `restart()` restarts the container first, so code
    changes still reach a fresh process.
    """
    define(config)
    if http_status(xqueue_url(config)) == 200:
        return 200
    places = paths(config)
    command = ('umask 077; mkdir -p %s; '
               'set -a; . %s; set +a; exec %s manage.py runserver 0.0.0.0:%d --noreload '
               '>> %s/runserver.log 2>&1'
               % (XQUEUE_LOG_DIR, XQUEUE_ENV_MOUNT, XQUEUE_PYTHON, RUNSERVER_PORT, XQUEUE_LOG_DIR))
    subprocess.run(['docker', 'exec', '-d', '-w', XQUEUE_MOUNT, places['container'], 'sh', '-c', command],
                   check=True, env=environment(config))
    return wait_for_health(config)


def http_status(url, path=HEALTH_PATH, timeout=5):
    try:
        with urllib.request.urlopen(url + path, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (urllib.error.URLError, OSError):
        return None


def wait_for_health(config, timeout=HEALTH_TIMEOUT, interval=3, sleep=time.sleep, clock=time.monotonic):
    url = xqueue_url(config)
    deadline = clock() + timeout
    while True:
        code = http_status(url)
        if code == 200 or clock() >= deadline:
            if code != 200:
                fail('XQueue %s did not return 200 within %ds (last: %s)' % (HEALTH_PATH, timeout, code))
            return code
        sleep(interval)


def services(config):
    """Start the HTTP process and assert health; this is the last XQueue stage."""
    define(config)
    start_http(config)
    print('PASS xqueue services', config['run_id'], xqueue_url(config) + HEALTH_PATH)


def restart(config, timeout=HEALTH_TIMEOUT):
    """Restart the XQueue container and re-dispatch the HTTP process after code changes."""
    define(config)
    ownership(config)
    # The container's bind mount names this path, so a removed file makes `docker restart`
    # fail outright; rewriting it is idempotent and keeps the mount satisfiable.
    write_env_file(config)
    subprocess.run(['docker', 'restart', paths(config)['container']], check=True, stdout=subprocess.DEVNULL)
    return start_http(config)


def status(config):
    """Read-only row describing the XQueue container, plus its status code."""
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
    return {'name': places['container'], 'state': info['state'], 'ports': published}, http_status(xqueue_url(config))


def destroy_plan(config):
    """Resources this run owns for XQueue, for destroy_run.py to consider."""
    if not xqueue_enabled(config):
        return [], []
    places = paths(config)
    return [places['container']], [places['volume']]


def shell_argv(config):
    """Interactive XQueue shell with the venv first on PATH; leaves no evidence, like shell.py."""
    define(config)
    ownership(config)
    return ['docker', 'exec', '-it', '-w', XQUEUE_MOUNT, '-e', 'TERM',
            paths(config)['container'], 'sh', '-c',
            'set -a; . %s; set +a; export PATH=%s/bin:$PATH; '
            'echo "=== xqueue py313 shell (%s) ==="; exec bash'
            % (XQUEUE_ENV_MOUNT, XQUEUE_VENV, XQUEUE_SETTINGS)]


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('phase', choices=['create', 'install', 'schema', 'migrate', 'check', 'test',
                                          'services', 'restart', 'status'])
    parser.add_argument('selectors', nargs='*', help='pytest selectors, for the test phase only')
    args = parser.parse_args()
    config = load_config(args.config)
    if args.phase == 'create':
        create(config)
    elif args.phase == 'install':
        install(config)
    elif args.phase == 'schema':
        schema(config)
    elif args.phase == 'migrate':
        migrate(config)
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
        print('xqueue', config['run_id'], state['name'], state['state'], state['ports'], 'status=' + str(code))


if __name__ == '__main__':
    main()
