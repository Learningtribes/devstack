"""Run bounded manage.py lms commands the way cron/ops wrappers do."""
import os
import subprocess
import sys

import django

django.setup()

PY = '/edx/app/edxapp/venvs/edxapp/bin/python'
PLATFORM = '/edx/app/edxapp/edx-platform'


def manage(*args):
    env = dict(os.environ)
    env['PYTHONPATH'] = '/startup:/startup/settings:' + env.get('PYTHONPATH', '')
    return subprocess.run(
        [PY, 'manage.py', 'lms', *args],
        capture_output=True,
        text=True,
        cwd=PLATFORM,
        timeout=300,
        env=env,
    )


def main():
    checks = []

    def record(name, completed):
        ok = completed.returncode == 0
        checks.append((name, ok, completed.returncode))
        tail = (completed.stdout + completed.stderr).strip().splitlines()
        summary = tail[-1][:120] if tail else ''
        print('{:<50} {} rc={} {}'.format(name, 'PASS' if ok else 'FAIL', completed.returncode, summary))

    record('manage.py lms check', manage('check'))
    window = ('--after', '1999-01-01', '--before', '2000-01-01')
    record(
        'fail_old_tasks PROGRESS --dry-run',
        manage('fail_old_tasks', 'PROGRESS', '--dry-run', *window),
    )
    record(
        'fail_old_tasks QUEUING --dry-run',
        manage('fail_old_tasks', 'QUEUING', '--dry-run', *window),
    )

    failed = [name for name, ok, _ in checks if not ok]
    if failed:
        print('FAIL manage probes:', '; '.join(failed), file=sys.stderr)
        raise SystemExit(1)
    print('PASS manage.py lms check and fail_old_tasks dry-run exit codes')


if __name__ == '__main__':
    main()