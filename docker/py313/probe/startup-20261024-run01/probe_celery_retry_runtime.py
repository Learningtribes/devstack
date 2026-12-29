"""Prove a real broker worker retries a task that raises django.db.OperationalError."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import django

django.setup()

from celery import current_app, shared_task
from django.conf import settings
from django.db import OperationalError

TIMEOUT = int(os.environ.get('BRINGUP_WORKER_PROBE_TIMEOUT', '180'))
ROOT = Path(os.environ.get('BRINGUP_APP_ROOT', '/edx/app/edxapp')) / 'py313'
EVIDENCE_PATH = ROOT / 'celery-retry-probe-latest.json'
STATE_PATH = ROOT / 'celery-retry-probe-state.json'
LOG_PATH = ROOT / 'logs' / 'celery-retry-probe-worker.log'


@shared_task(bind=True, max_retries=2, name='py313.probe.operational_error_retry')
def operational_error_retry_probe(self, state_path):
    state_path = Path(state_path)
    state = json.loads(state_path.read_text()) if state_path.exists() else {'attempts': []}
    attempt = len(state['attempts']) + 1
    state['attempts'].append({'attempt': attempt, 'task_id': self.request.id, 'retries': self.request.retries})
    state_path.write_text(json.dumps(state, sort_keys=True))
    if attempt == 1:
        raise self.retry(exc=OperationalError('simulated runtime DB OperationalError'), countdown=1)
    return {'attempt': attempt, 'task_id': self.request.id, 'retries': self.request.retries}


def main():
    if settings.CELERY_TASK_ALWAYS_EAGER:
        raise AssertionError('CELERY_TASK_ALWAYS_EAGER must be False')
    prefix = os.environ.get('BRINGUP_TASK_QUEUE_PREFIX')
    if not prefix:
        raise AssertionError('BRINGUP_TASK_QUEUE_PREFIX is required')
    queue = prefix + '.lms.retry_probe'
    ROOT.mkdir(parents=True, exist_ok=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.unlink(missing_ok=True)
    env = os.environ.copy()
    parts = [part for part in env.get('PYTHONPATH', '').split(os.pathsep) if part]
    if '/startup' not in parts:
        parts.insert(0, '/startup')
    env['PYTHONPATH'] = os.pathsep.join(parts)
    log = LOG_PATH.open('ab')
    worker = subprocess.Popen(
        [sys.executable, '-m', 'celery', '-A', 'lms.celery:APP', 'worker',
         '--loglevel=INFO', '--pool=solo', '--hostname=py313-retry-probe@%h',
         '--queues=' + queue, '--include=probe_celery_retry_runtime'],
        cwd=os.environ.get('BRINGUP_PLATFORM_ROOT', '/edx/app/edxapp/edx-platform'),
        env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
    )
    result = None
    try:
        started = time.monotonic()
        async_result = operational_error_retry_probe.apply_async(
            kwargs={'state_path': str(STATE_PATH)}, queue=queue,
        )
        result = async_result.get(timeout=TIMEOUT, propagate=True)
        elapsed = round(time.monotonic() - started, 2)
        state = json.loads(STATE_PATH.read_text())
        attempts = state.get('attempts', [])
        if len(attempts) != 2 or [a['retries'] for a in attempts] != [0, 1]:
            raise AssertionError('expected two attempts with retries 0 then 1: {!r}'.format(attempts))
        if result.get('attempt') != 2 or result.get('task_id') != async_result.id:
            raise AssertionError('unexpected retry result: {!r}'.format(result))
        evidence = {
            'queue': queue,
            'task': 'py313.probe.operational_error_retry',
            'task_id': async_result.id,
            'attempts': attempts,
            'result': result,
            'elapsed_s': elapsed,
            'max_retries': operational_error_retry_probe.max_retries,
        }
        EVIDENCE_PATH.write_text(json.dumps(evidence, indent=2, sort_keys=True) + '\n')
        EVIDENCE_PATH.chmod(0o600)
        print(
            'PASS celery runtime OperationalError retry: %d attempts, retries %s, %.1fs, queue=%s'
            % (len(attempts), [a['retries'] for a in attempts], elapsed, queue),
            flush=True,
        )
        print(json.dumps(evidence, indent=2, sort_keys=True), flush=True)
    except Exception:
        try:
            print('--- worker log tail ---', flush=True)
            print(LOG_PATH.read_text()[-4000:], flush=True)
        except OSError:
            pass
        raise
    finally:
        if worker.poll() is None:
            os.killpg(worker.pid, signal.SIGTERM)
            try:
                worker.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(worker.pid, signal.SIGKILL)
                worker.wait(timeout=10)
        log.close()


if __name__ == '__main__':
    main()
