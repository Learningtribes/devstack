"""Verify isolated Celery queue names on the broker and grades-task routing."""
import json
import os
import time
from pathlib import Path

import django

django.setup()

from celery import current_app
from django.conf import settings
from django.contrib.auth import get_user_model

from acceptance_context import course_key
from common.djangoapps.student.models import CourseEnrollment
from lms.djangoapps.grades.tasks import (
    calculate_course_progress,
    recalculate_course_and_subsection_grades_for_user,
)

TIMEOUT = int(os.environ.get('BRINGUP_WORKER_PROBE_TIMEOUT', '180'))
ROOT = Path(os.environ.get('BRINGUP_APP_ROOT', '/edx/app/edxapp')) / 'py313'
EVIDENCE_PATH = ROOT / 'celery-routing-probe-latest.json'


def expected_queues(prefix):
    return [
        f'{prefix}.{service}.{priority}'
        for service in ('lms', 'cms')
        for priority in ('high', 'default', 'low', 'high_mem')
    ]


def main():
    if settings.CELERY_TASK_ALWAYS_EAGER:
        raise AssertionError('CELERY_TASK_ALWAYS_EAGER must be False')

    prefix = os.environ.get('BRINGUP_TASK_QUEUE_PREFIX')
    if not prefix:
        raise AssertionError('BRINGUP_TASK_QUEUE_PREFIX is required')

    queues = expected_queues(prefix)
    conn = current_app.connection()
    conn.ensure_connection(max_retries=5)
    missing = []
    with conn.channel() as channel:
        for name in queues:
            try:
                channel.queue_declare(queue=name, passive=True)
            except Exception:
                missing.append(name)
    if missing:
        raise AssertionError('passive queue_declare failed for: {}'.format(missing))

    grades_route = settings.CELERY_ROUTES.get('lms.djangoapps.grades.tasks.*')
    expected_grade_queue = f'{prefix}.lms.default'
    if not grades_route or grades_route.get('queue') != expected_grade_queue:
        raise AssertionError(
            'grades tasks must route to {}; got {}'.format(expected_grade_queue, grades_route)
        )

    for setting_name in (
        'CELERY_DEFAULT_QUEUE',
        'HIGH_PRIORITY_QUEUE',
        'LOW_PRIORITY_QUEUE',
        'RECALCULATE_PROGRESS_ROUTING_KEY',
    ):
        value = getattr(settings, setting_name, None)
        if not value or not str(value).startswith(prefix):
            raise AssertionError('{} must use queue prefix {}; got {!r}'.format(setting_name, prefix, value))

    credentials = json.loads(Path('/startup/.acceptance-credentials.json').read_text())
    if credentials['run_id'] != os.environ['BRINGUP_REPLAY_ID']:
        raise AssertionError('acceptance credentials run_id mismatch')

    course = course_key()
    learner = get_user_model().objects.get(username=credentials['learner']['username'])
    if not CourseEnrollment.is_enrolled(learner, course):
        raise AssertionError('learner not enrolled in acceptance course')

    grade_kwargs = {'user_id': learner.id, 'course_key': str(course)}
    progress_kwargs = {'course_id': str(course), 'user_id': learner.id}
    records = []
    for label, task, kwargs in (
        ('idempotent_progress_1', calculate_course_progress, progress_kwargs),
        ('idempotent_progress_2', calculate_course_progress, progress_kwargs),
        ('idempotent_grade_recalc_1', recalculate_course_and_subsection_grades_for_user, grade_kwargs),
        ('idempotent_grade_recalc_2', recalculate_course_and_subsection_grades_for_user, grade_kwargs),
    ):
        started = time.monotonic()
        async_result = task.apply_async(kwargs=kwargs)
        async_result.get(timeout=TIMEOUT, propagate=True)
        records.append(
            {
                'label': label,
                'task': task.name,
                'task_id': async_result.id,
                'elapsed_s': round(time.monotonic() - started, 2),
            }
        )

    evidence = {
        'run_id': credentials['run_id'],
        'queue_prefix': prefix,
        'queues_verified': queues,
        'grades_route': grades_route,
        'celery_retry_budget': {
            'calculate_course_progress': calculate_course_progress.max_retries,
            'recalculate_course_and_subsection_grades_for_user': (
                recalculate_course_and_subsection_grades_for_user.max_retries
            ),
        },
        'idempotent_dispatches': records,
    }
    EVIDENCE_PATH.write_text(json.dumps(evidence, indent=2, sort_keys=True) + '\n')
    EVIDENCE_PATH.chmod(0o600)
    print('PASS celery routing: {} prefixed queues, grades->{}.default, double dispatch ok'.format(
        len(queues), prefix,
    ))
    print(json.dumps(evidence, indent=2, sort_keys=True), flush=True)


if __name__ == '__main__':
    main()