"""Idempotent milestone relationship types for MILESTONES_APP bringup."""
import django

django.setup()

from common.djangoapps.util.milestones_helpers import seed_milestone_relationship_types

seed_milestone_relationship_types()
print('PASS milestone relationship types seeded')