"""Tests for heartbeats."""

from datetime import timedelta

from django.utils import timezone

from audit.models import DomainEvent
from heartbeats.models import Heartbeat, HeartbeatEvent
from heartbeats.services import check_overdue_heartbeats, record_ping
from heartbeats.tasks import check_heartbeats


def _make_heartbeat(tenant, **kwargs):
    user, organization, workspace = tenant
    defaults = dict(
        organization=organization,
        workspace=workspace,
        name="cron-nightly",
        period_seconds=3600,
        grace_seconds=300,
    )
    defaults.update(kwargs)
    return Heartbeat.objects.create(**defaults)


def test_record_ping_updates_status_and_last_ping(tenant):
    heartbeat = _make_heartbeat(tenant)
    before = timezone.now()

    result = record_ping(heartbeat.ping_token)

    assert result is not None
    heartbeat.refresh_from_db()
    assert heartbeat.status == Heartbeat.Status.UP
    assert heartbeat.last_ping_at is not None and heartbeat.last_ping_at >= before
    assert heartbeat.expected_by is not None and heartbeat.expected_by > heartbeat.last_ping_at
    assert heartbeat.consecutive_misses == 0
    assert HeartbeatEvent.objects.filter(heartbeat=heartbeat, kind=HeartbeatEvent.Kind.PING).count() == 1


def test_record_ping_unknown_token_returns_none(tenant):
    _make_heartbeat(tenant)
    assert record_ping("does-not-exist") is None


def test_check_overdue_marks_down_and_emits_event(tenant):
    heartbeat = _make_heartbeat(
        tenant, status=Heartbeat.Status.UP, expected_by=timezone.now() - timedelta(seconds=1)
    )

    marked = check_overdue_heartbeats()

    assert marked == 1
    heartbeat.refresh_from_db()
    assert heartbeat.status == Heartbeat.Status.DOWN
    assert heartbeat.consecutive_misses == 1
    assert HeartbeatEvent.objects.filter(heartbeat=heartbeat, kind=HeartbeatEvent.Kind.MISSED).count() == 1
    assert DomainEvent.objects.filter(
        organization=heartbeat.organization, event_type="HeartbeatMissed", aggregate_id=str(heartbeat.id)
    ).exists()


def test_check_task_returns_count(tenant):
    _make_heartbeat(tenant, status=Heartbeat.Status.UP, expected_by=timezone.now() - timedelta(seconds=1))
    assert check_heartbeats.apply().get() == 1


def test_ping_after_miss_recovers(tenant):
    heartbeat = _make_heartbeat(
        tenant, status=Heartbeat.Status.UP, expected_by=timezone.now() - timedelta(seconds=1)
    )
    check_overdue_heartbeats()
    heartbeat.refresh_from_db()
    assert heartbeat.status == Heartbeat.Status.DOWN

    result = record_ping(heartbeat.ping_token)

    assert result is not None
    heartbeat.refresh_from_db()
    assert heartbeat.status == Heartbeat.Status.UP
    assert heartbeat.consecutive_misses == 0
    assert HeartbeatEvent.objects.filter(heartbeat=heartbeat, kind=HeartbeatEvent.Kind.RECOVERED).count() == 1
    assert DomainEvent.objects.filter(
        organization=heartbeat.organization, event_type="HeartbeatRecovered", aggregate_id=str(heartbeat.id)
    ).exists()


def test_paused_heartbeat_is_not_pinged_or_marked_down(tenant):
    heartbeat = _make_heartbeat(
        tenant, status=Heartbeat.Status.PAUSED, expected_by=timezone.now() - timedelta(seconds=1)
    )
    assert record_ping(heartbeat.ping_token) is None
    assert check_overdue_heartbeats() == 0
    heartbeat.refresh_from_db()
    assert heartbeat.status == Heartbeat.Status.PAUSED
