"""Tests for the oncall app: rotation, maintenance muting, and escalation."""
import datetime

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from oncall.models import (
    EscalationPolicy,
    EscalationStep,
    MaintenanceWindow,
    OnCallMember,
    OnCallSchedule,
)
from oncall.services import current_on_call, is_muted, resolve_escalation
from organizations.models import Organization


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Acme", slug="acme")


@pytest.fixture
def anchor():
    # Fixed, timezone-aware anchor for deterministic rotation math.
    return timezone.make_aware(datetime.datetime(2026, 1, 1, 0, 0, 0))


def _make_user(i):
    return get_user_model().objects.create_user(
        username=f"resp{i}", password="pw", email=f"resp{i}@example.com"
    )


class TestRotation:
    def test_current_on_call_rotates_deterministically(self, org, anchor):
        schedule = OnCallSchedule.objects.create(
            organization=org, name="primary", rotation_hours=168, anchor=anchor
        )
        users = [_make_user(i) for i in range(3)]
        for order, user in enumerate(users):
            OnCallMember.objects.create(schedule=schedule, user=user, order=order)

        # Slot 0 at the anchor -> first member.
        assert current_on_call(schedule, at=anchor) == users[0]
        # 169h in -> slot 1 -> second member (rotation is 168h weekly).
        assert current_on_call(schedule, at=anchor + datetime.timedelta(hours=169)) == users[1]
        # Two rotations later -> slot 2 -> third member.
        assert current_on_call(schedule, at=anchor + datetime.timedelta(hours=337)) == users[2]
        # Three rotations later -> wraps back to first member.
        assert current_on_call(schedule, at=anchor + datetime.timedelta(hours=505)) == users[0]

    def test_current_on_call_empty_schedule(self, org, anchor):
        schedule = OnCallSchedule.objects.create(
            organization=org, name="empty", rotation_hours=168, anchor=anchor
        )
        assert current_on_call(schedule, at=anchor) is None


class TestMaintenanceWindow:
    def test_is_muted_inside_and_outside_window(self, org):
        now = timezone.now()
        MaintenanceWindow.objects.create(
            organization=org,
            name="deploy",
            starts_at=now - datetime.timedelta(hours=1),
            ends_at=now + datetime.timedelta(hours=1),
            active=True,
        )
        # Inside the window.
        assert MaintenanceWindow.is_muted(org, at=now) is True
        assert is_muted(org, at=now) is True
        # Outside the window (two hours after it ended).
        assert MaintenanceWindow.is_muted(org, at=now + datetime.timedelta(hours=3)) is False
        assert is_muted(org, at=now + datetime.timedelta(hours=3)) is False

    def test_inactive_window_does_not_mute(self, org):
        now = timezone.now()
        MaintenanceWindow.objects.create(
            organization=org,
            name="disabled",
            starts_at=now - datetime.timedelta(hours=1),
            ends_at=now + datetime.timedelta(hours=1),
            active=False,
        )
        assert MaintenanceWindow.is_muted(org, at=now) is False


class TestEscalation:
    def test_resolve_escalation_ordered_recipients(self, org, anchor):
        schedule = OnCallSchedule.objects.create(
            organization=org, name="primary", rotation_hours=168, anchor=anchor
        )
        user = _make_user(0)
        OnCallMember.objects.create(schedule=schedule, user=user, order=0)

        policy = EscalationPolicy.objects.create(organization=org, name="sev1")
        # Deliberately create out of order to prove ordering by step_order.
        EscalationStep.objects.create(
            policy=policy, step_order=2, delay_minutes=15, target_email="manager@example.com"
        )
        EscalationStep.objects.create(
            policy=policy, step_order=1, delay_minutes=0, schedule=schedule
        )

        resolved = resolve_escalation(policy, at=anchor)
        assert [s["step_order"] for s in resolved] == [1, 2]
        assert resolved[0]["recipient"] == user.email
        assert resolved[0]["delay_minutes"] == 0
        assert resolved[1]["recipient"] == "manager@example.com"
        assert resolved[1]["delay_minutes"] == 15
