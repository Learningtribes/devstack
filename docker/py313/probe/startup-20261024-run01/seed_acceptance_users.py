"""Seed named local acceptance users; never print their passwords."""
import json
import os
from pathlib import Path
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from common.djangoapps.student.models import UserProfile
from common.djangoapps.student.roles import (
    GLOBAL_INSTRUCTOR_ACCESS_GROUP,
    GLOBAL_PLATFORM_ADMIN_ACCESS_GROUP,
    STUDIO_ADMIN_ACCESS_GROUP,
)
from database_guard import is_replay_database
from common.djangoapps.util.milestones_helpers import seed_milestone_relationship_types

credentials = json.loads(Path('/startup/.acceptance-credentials.json').read_text())
run_id = os.environ['BRINGUP_REPLAY_ID']

# is_staff: Django staff flag; groups: the exact permission-group set for the identity.
# staff/other_org stay Django non-staff content editors (Studio Admin only): replay probes
# assert `not staff.is_staff`; platform-admin-level identities are separate roles.
ROLE_SPECS = {
    'staff': {'is_staff': False, 'groups': {STUDIO_ADMIN_ACCESS_GROUP}},
    'other_org': {'is_staff': False, 'groups': {STUDIO_ADMIN_ACCESS_GROUP}},
    'platform_super_admin': {
        'is_staff': True,
        'groups': {STUDIO_ADMIN_ACCESS_GROUP, GLOBAL_PLATFORM_ADMIN_ACCESS_GROUP},
    },
    'platform_admin': {'is_staff': True, 'groups': {STUDIO_ADMIN_ACCESS_GROUP}},
    'learner': {'is_staff': False, 'groups': set()},
    'learner2': {'is_staff': False, 'groups': set()},
    'global_instructor': {'is_staff': False, 'groups': {GLOBAL_INSTRUCTOR_ACCESS_GROUP}},
}

# The credential file only proves these identities belong to this run; it says nothing about
# which database is about to receive them. Creating staff users in someone else's database is
# not reversible by rerunning this script, so refuse unless the name is this replay's.
assert is_replay_database(settings.DATABASES['default']['NAME'], ('py313_',)), \
    'Refusing to seed acceptance identities into a database outside this replay'
assert credentials.get('run_id') == run_id, 'Protected acceptance identities belong to another run'
assert set(credentials) == {'run_id', *ROLE_SPECS}, 'Unexpected acceptance identity set'

for role, spec in ROLE_SPECS.items():
    values = credentials[role]
    should_be_django_staff = spec['is_staff']
    assert values['username'] == f'py313_{run_id}_{role}'
    assert values['email'] == values['username'] + '@example.test'
    user, created = get_user_model().objects.get_or_create(
        username=values['username'],
        defaults={'email': values['email'], 'is_active': True, 'is_staff': should_be_django_staff},
    )
    if created:
        user.set_password(values['password'])
    else:
        # Prove the existing identity is this run's own before touching any flag or group:
        # a foreign or drifted user must fail here with nothing mutated or persisted.
        assert user.email == values['email'], \
            'Existing acceptance identity has a different email; refusing overwrite'
        assert user.check_password(values['password']), 'Existing acceptance credentials differ; refusing overwrite'
        user.is_staff = should_be_django_staff
    # Converge the identity to the run spec. Run-scoped identities hold no state of their
    # own: force the flags and the exact managed-group membership so a drifted row returns
    # to ROLE_SPECS instead of keeping stale privileges or stale groups.
    user.is_active = True
    user.is_superuser = False
    user.save()
    managed_groups = [Group.objects.get_or_create(name=group_name)[0] for group_name in spec['groups']]
    user.groups.set(managed_groups)
    assert user.is_staff is should_be_django_staff and not user.is_superuser
    assert set(user.groups.values_list('name', flat=True)) == set(spec['groups'])
    UserProfile.objects.get_or_create(user=user, defaults={'name': 'Local acceptance ' + role.replace('_', ' ')})
    print('Acceptance role ready:', role, 'created:', created)

seed_milestone_relationship_types()
print('Milestone relationship types ready')