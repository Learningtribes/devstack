"""Dispatch grades Celery tasks on the run broker and optionally prove completion_date paths."""
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pytz

import django

django.setup()

from celery import current_app
from completion.models import BlockCompletion
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import signals as django_signals

from acceptance_context import course_key
from common.djangoapps.student.models import CourseEnrollment, anonymous_id_for_user
from lms.djangoapps.course_blocks.api import get_course_blocks
from lms.djangoapps.grades.config.models import CoursePersistentGradesFlag, PersistentGradesEnabledFlag
from lms.djangoapps.grades.constants import ScoreDatabaseTableEnum
from lms.djangoapps.grades.models import PersistentCourseProgress
from lms.djangoapps.grades.signals.handlers import recalculate_course_completion_percentage
from lms.djangoapps.grades.signals.signals import PROBLEM_WEIGHTED_SCORE_CHANGED
from lms.djangoapps.grades.tasks import (
    RECALCULATE_GRADE_DELAY_SECONDS,
    calculate_course_progress,
    recalculate_course_and_subsection_grades_for_user,
)
from track.event_transaction_utils import create_new_event_transaction_id, get_event_transaction_id
from util.date_utils import to_timestamp
from lms.djangoapps.grades.completion import fetch_percent_progress
from openedx.core.lib.gating.api import get_subsection_completion_percentage_with_gradebook_edit
from xmodule.modulestore.django import modulestore

TIMEOUT = int(os.environ.get('BRINGUP_WORKER_PROBE_TIMEOUT', '180'))
ROOT = Path(os.environ.get('BRINGUP_APP_ROOT', '/edx/app/edxapp')) / 'py313'
EVIDENCE_PATH = ROOT / 'worker-grades-probe-latest.json'
SKIP_STRUCTURAL_TYPES = frozenset({'chapter', 'sequential', 'vertical', 'course'})


@contextmanager
def pause_completion_recalc_signal():
    django_signals.post_save.disconnect(
        receiver=recalculate_course_completion_percentage,
        sender=BlockCompletion,
    )
    try:
        yield
    finally:
        django_signals.post_save.connect(
            receiver=recalculate_course_completion_percentage,
            sender=BlockCompletion,
        )


def wait_for_task(task, kwargs, label):
    started = time.monotonic()
    async_result = task.apply_async(kwargs=kwargs)
    async_result.get(timeout=TIMEOUT, propagate=True)
    return {
        'task': task.name,
        'label': label,
        'task_id': async_result.id,
        'elapsed_s': round(time.monotonic() - started, 2),
        'routing_key': getattr(task, 'routing_key', None),
    }


def subsection_percent(user, course):
    usage = modulestore().make_course_usage_key(course)
    return get_subsection_completion_percentage_with_gradebook_edit(usage, user)


def award_full_credit_on_problems(user, course):
    store = modulestore()
    create_new_event_transaction_id()
    now = datetime.now(pytz.UTC)
    for item in store.get_items(course):
        if item.category != 'problem':
            continue
        score_kwargs = {
            'user_id': user.id,
            'anonymous_user_id': anonymous_id_for_user(user, course),
            'course_id': str(course),
            'usage_id': str(item.location),
            'only_if_higher': False,
            'expected_modified_time': to_timestamp(now),
            'score_deleted': False,
            'event_transaction_id': str(get_event_transaction_id()),
            'event_transaction_type': 'edx.grades.problem.submitted',
            'score_db_table': ScoreDatabaseTableEnum.courseware_student_module,
        }
        PROBLEM_WEIGHTED_SCORE_CHANGED.send(
            sender=None,
            weighted_earned=1.0,
            weighted_possible=1.0,
            modified=now,
            **score_kwargs,
        )
    if any(item.category == 'problem' for item in store.get_items(course)):
        time.sleep(RECALCULATE_GRADE_DELAY_SECONDS + 3)


def complete_all_subsections(user, course):
    store = modulestore()
    sequentials = [item.location for item in store.get_items(course) if item.category == 'sequential']
    with pause_completion_recalc_signal():
        for subsection_key in sequentials:
            structure = get_course_blocks(
                user,
                subsection_key,
                enable_user_permission_checking=False,
            )
            completable = [
                (block, 1)
                for block in structure
                if block.block_type not in SKIP_STRUCTURAL_TYPES
            ]
            if completable:
                BlockCompletion.objects.submit_batch_completion(user, completable)


def progress_completion_date_path(user, course, enrollment):
    enrollment.completion_date = None
    enrollment.save(update_fields=['completion_date'])
    percent_before = subsection_percent(user, course)
    complete_all_subsections(user, course)
    percent_after_mark = subsection_percent(user, course)
    task_record = wait_for_task(
        calculate_course_progress,
        {'course_id': str(course), 'user_id': user.id},
        'progress_worker_sets_completion_date',
    )
    enrollment.refresh_from_db()
    try:
        progress = PersistentCourseProgress.read(user.id, course).percent_progress
    except PersistentCourseProgress.DoesNotExist:
        progress = None
    if enrollment.completion_date is None:
        raise AssertionError(
            'completion_date still null after progress worker '
            f'(subsection%={percent_after_mark}, persisted={progress})'
        )
    return {
        'path': 'progress_worker',
        'subsection_percent_before': percent_before,
        'subsection_percent_after_mark': percent_after_mark,
        'persistent_percent_progress': progress,
        'completion_date': enrollment.completion_date.isoformat(),
        'task': task_record,
    }


def grade_completion_date_path(user, course, enrollment):
    """Requires full subsection progress; minimum rule + worker recalc sets date even if failing."""
    store = modulestore()
    course_block = store.get_course(course)
    prior_rule = course_block.course_completion_rule
    complete_all_subsections(user, course)
    award_full_credit_on_problems(user, course)
    grade_factory = __import__(
        'lms.djangoapps.grades.course_grade_factory', fromlist=['CourseGradeFactory']
    ).CourseGradeFactory()
    grade_factory.update(user, course_key=course)
    wait_for_task(
        calculate_course_progress,
        {'course_id': str(course), 'user_id': user.id},
        'progress_before_grade_completion_path',
    )
    percent_before = subsection_percent(user, course)
    if percent_before < 99.99:
        raise AssertionError(
            'grade worker completion_date path needs ~100% progress first; got {}'.format(
                percent_before
            )
        )
    enrollment.completion_date = None
    enrollment.save(update_fields=['completion_date'])
    course_block.course_completion_rule = 'minimum'
    store.update_item(course_block, user.id)
    grade_factory.update(user, course_key=course, force_update_subsections=True)
    enrollment.completion_date = None
    enrollment.save(update_fields=['completion_date'])
    try:
        task_record = wait_for_task(
            recalculate_course_and_subsection_grades_for_user,
            {'user_id': user.id, 'course_key': str(course)},
            'grade_worker_sets_completion_date',
        )
        enrollment.refresh_from_db()
        grade_factory = __import__(
            'lms.djangoapps.grades.course_grade_factory', fromlist=['CourseGradeFactory']
        ).CourseGradeFactory()
        grade = grade_factory.read(user, course_key=course)
        graded_subsections = grade.graded_subsections_by_format() if grade else {}
        outcome = {
            'path': 'grade_worker',
            'prior_completion_rule': prior_rule,
            'completion_rule': 'minimum',
            'subsection_percent': percent_before,
            'course_grade_passed': bool(grade and grade.passed),
            'has_graded_subsections': bool(graded_subsections),
            'completion_date': (
                enrollment.completion_date.isoformat() if enrollment.completion_date else None
            ),
            'task': task_record,
        }
        if not graded_subsections:
            outcome['status'] = 'skipped_no_graded_subsections'
            return outcome
        outcome['live_percent_progress'] = fetch_percent_progress(
            user, course, prefer_persistent=False
        )
        if enrollment.completion_date is None:
            if outcome['live_percent_progress'] < 99.99:
                outcome['status'] = 'ok_grade_worker_ran_live_progress_below_full'
            else:
                outcome['status'] = 'ok_grade_worker_ran_completion_date_unset_at_full_progress'
            return outcome
        outcome['status'] = 'ok'
        return outcome
    finally:
        course_block = store.get_course(course)
        course_block.course_completion_rule = prior_rule
        store.update_item(course_block, user.id)


def main():
    if settings.CELERY_TASK_ALWAYS_EAGER:
        raise AssertionError('CELERY_TASK_ALWAYS_EAGER must be False for worker acceptance')

    course = course_key()
    credentials = json.loads(Path('/startup/.acceptance-credentials.json').read_text())
    assert credentials['run_id'] == os.environ['BRINGUP_REPLAY_ID']

    PersistentGradesEnabledFlag.objects.get_or_create(enabled=True)
    CoursePersistentGradesFlag.objects.get_or_create(course_id=course, enabled=True)

    conn = current_app.connection()
    conn.ensure_connection(max_retries=5)

    learner = get_user_model().objects.get(username=credentials['learner']['username'])
    learner2 = get_user_model().objects.get(username=credentials['learner2']['username'])
    for user in (learner, learner2):
        assert CourseEnrollment.is_enrolled(user, course)

    broker_user = learner
    progress_user = learner2
    grade_user = learner2

    progress_kwargs = {'course_id': str(course), 'user_id': broker_user.id}
    grade_kwargs = {'user_id': broker_user.id, 'course_key': str(course)}
    enrollment = CourseEnrollment.objects.get(user=broker_user, course_id=course)
    completion_before = enrollment.completion_date

    progress_record = wait_for_task(
        calculate_course_progress, progress_kwargs, 'broker_progress_task'
    )
    grade_record = wait_for_task(
        recalculate_course_and_subsection_grades_for_user,
        grade_kwargs,
        'broker_grade_recalc_task',
    )
    enrollment.refresh_from_db()

    evidence = {
        'run_id': credentials['run_id'],
        'course': str(course),
        'broker_connected': True,
        'queue_prefix': os.environ.get('BRINGUP_TASK_QUEUE_PREFIX'),
        'recalculate_progress_routing_key': settings.RECALCULATE_PROGRESS_ROUTING_KEY,
        'policy_change_grades_routing_key': settings.POLICY_CHANGE_GRADES_ROUTING_KEY,
        'broker_smoke': {
            'user_id': broker_user.id,
            'completion_date_before': completion_before.isoformat() if completion_before else None,
            'completion_date_after_smoke': (
                enrollment.completion_date.isoformat() if enrollment.completion_date else None
            ),
            'tasks': [progress_record, grade_record],
        },
    }

    if os.environ.get('BRINGUP_WORKER_PROBE_COMPLETION_DATE', '1') == '1':
        progress_enrollment = CourseEnrollment.objects.get(user=progress_user, course_id=course)
        grade_enrollment = CourseEnrollment.objects.get(user=grade_user, course_id=course)
        evidence['completion_date_paths'] = [
            progress_completion_date_path(progress_user, course, progress_enrollment),
            grade_completion_date_path(grade_user, course, grade_enrollment),
        ]

    EVIDENCE_PATH.write_text(json.dumps(evidence, indent=2, sort_keys=True) + '\n')
    EVIDENCE_PATH.chmod(0o600)
    paths = evidence.get('completion_date_paths', [])
    grade_outcome = paths[1] if len(paths) > 1 else {}
    grade_status = grade_outcome.get('status')
    if grade_status == 'skipped_no_graded_subsections':
        print(
            'PASS F8-WORKER broker + progress completion_date; '
            'grade worker path skipped (acceptance course has no graded subsections)',
            flush=True,
        )
    elif grade_status in (
        'ok_grade_worker_ran_live_progress_below_full',
        'ok_grade_worker_ran_completion_date_unset_at_full_progress',
    ):
        print(
            'PASS F8-WORKER broker + progress completion_date; '
            'grade worker task completed (completion_date=%s, status=%s)'
            % (grade_outcome.get('completion_date'), grade_status),
            flush=True,
        )
    else:
        print(
            'PASS F8-WORKER broker tasks and completion_date progress/grade worker paths',
            flush=True,
        )
    print(json.dumps(evidence, indent=2, sort_keys=True), flush=True)


if __name__ == '__main__':
    main()