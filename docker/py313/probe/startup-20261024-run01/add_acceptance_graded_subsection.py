"""Publish a graded CAPA subsection on the acceptance course (idempotent).

Used by F8-WORKER so grade-recalc exercises graded_subsections_by_format().
"""
import json
import os
from pathlib import Path

import django

django.setup()

from django.contrib.auth import get_user_model
from opaque_keys.edx.keys import CourseKey
from xmodule.modulestore import ModuleStoreEnum
from xmodule.modulestore.django import modulestore

GRADED_SUBSECTION_NAME = 'Acceptance graded subsection'
BLOCK_ID_PREFIX = 'acceptance_graded'
PROBLEM_XML = """<problem display_name="Acceptance graded problem">
<multiplechoiceresponse>
  <p>Select the correct answer.</p>
  <choicegroup type="MultipleChoice">
    <choice correct="true">correct</choice>
    <choice correct="false">incorrect</choice>
  </choicegroup>
</multiplechoiceresponse>
</problem>"""


def main():
    course_id = CourseKey.from_string(os.environ['BRINGUP_ACCEPTANCE_COURSE_ID'])
    credentials = json.loads(Path('/startup/.acceptance-credentials.json').read_text())
    if credentials['run_id'] != os.environ['BRINGUP_REPLAY_ID']:
        raise SystemExit('acceptance credentials run_id mismatch')
    staff = get_user_model().objects.get(username=credentials['staff']['username'])
    user_id = staff.id
    store = modulestore()

    for item in store.get_items(course_id):
        if item.category == 'sequential' and item.display_name == GRADED_SUBSECTION_NAME:
            print('PASS graded acceptance subsection already present:', item.location)
            return

    chapters = [item for item in store.get_items(course_id) if item.category == 'chapter']
    if not chapters:
        raise SystemExit('acceptance course has no chapter; author the course first')
    parent_loc = chapters[0].location

    with store.bulk_operations(course_id):
        with store.branch_setting(ModuleStoreEnum.Branch.draft_preferred, course_id):
            seq = store.create_child(
                user_id,
                parent_loc,
                'sequential',
                block_id=BLOCK_ID_PREFIX + '_subsection',
                fields={
                    'display_name': GRADED_SUBSECTION_NAME,
                    'graded': True,
                    'format': 'Homework',
                },
            )
            vertical = store.create_child(
                user_id,
                seq.location,
                'vertical',
                block_id=BLOCK_ID_PREFIX + '_unit',
                fields={'display_name': 'Acceptance graded unit'},
            )
            store.create_child(
                user_id,
                vertical.location,
                'problem',
                block_id=BLOCK_ID_PREFIX + '_problem',
                fields={
                    'display_name': 'Acceptance graded problem',
                    'data': PROBLEM_XML,
                    'graded': True,
                },
            )
            store.publish(seq.location, user_id)
    print('PASS added graded acceptance subsection under', parent_loc)


if __name__ == '__main__':
    main()