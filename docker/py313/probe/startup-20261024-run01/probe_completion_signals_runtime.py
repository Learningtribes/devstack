"""Verify BlockCompletion post_save grade handlers disconnect and reconnect cleanly."""
import django

django.setup()

from completion.models import BlockCompletion
from django.db.models import signals as django_signals

from lms.djangoapps.grades.signals.handlers import recalculate_course_completion_percentage


def main():
    had_handler = django_signals.post_save.disconnect(
        receiver=recalculate_course_completion_percentage,
        sender=BlockCompletion,
    )
    django_signals.post_save.connect(
        receiver=recalculate_course_completion_percentage,
        sender=BlockCompletion,
    )
    if not django_signals.post_save.disconnect(
        receiver=recalculate_course_completion_percentage,
        sender=BlockCompletion,
    ):
        raise AssertionError('handler not connected after explicit reconnect')

    django_signals.post_save.connect(
        receiver=recalculate_course_completion_percentage,
        sender=BlockCompletion,
    )

    progress = __import__('lms.djangoapps.grades.tasks', fromlist=['calculate_course_progress']).calculate_course_progress
    grade = __import__(
        'lms.djangoapps.grades.tasks', fromlist=['recalculate_course_and_subsection_grades_for_user']
    ).recalculate_course_and_subsection_grades_for_user
    if progress.max_retries < 1 or grade.max_retries < 1:
        raise AssertionError('expected Celery retry budget on progress and grade tasks')

    print(
        'PASS completion signal disconnect/reconnect; had_handler=%s progress max_retries=%s grade max_retries=%s'
        % (had_handler, progress.max_retries, grade.max_retries),
        flush=True,
    )


if __name__ == '__main__':
    main()