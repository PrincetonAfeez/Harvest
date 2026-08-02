"""Tests for scheduler."""

from datetime import timedelta

from django.utils import timezone

from monitoring.models import HealthMonitor
from monitoring.services import claim_due_monitors, reap_stuck_monitors
from organizations.models import TenantContext
from urls.services import get_or_create_url_asset


def _make_monitor(tenant, **kwargs):
    user, organization, workspace = tenant
    asset, _ = get_or_create_url_asset(TenantContext(organization, workspace, user), "https://example.com/")
    defaults = dict(
        organization=organization,
        workspace=workspace,
        url_asset=asset,
        name="m",
        next_check_at=timezone.now() - timedelta(seconds=1),
    )
    defaults.update(kwargs)
    return HealthMonitor.objects.create(**defaults)


def test_claim_advances_and_marks_in_progress(tenant):
    monitor = _make_monitor(tenant, check_interval_seconds=300)
    claimed = claim_due_monitors()
    assert [c[0] for c in claimed] == [monitor.id]
    monitor.refresh_from_db()
    assert monitor.in_progress is True
    assert monitor.next_check_at > timezone.now()


def test_no_overlap_second_claim_skips_in_progress(tenant):
    _make_monitor(tenant)
    first = claim_due_monitors()
    second = claim_due_monitors()
    assert len(first) == 1
    assert second == []  # still in_progress -> not reclaimed


def test_reaper_clears_stuck_in_progress(tenant):
    monitor = _make_monitor(tenant)
    claim_due_monitors()
    monitor.refresh_from_db()
    # Simulate a worker that crashed long ago.
    HealthMonitor.objects.filter(id=monitor.id).update(
        in_progress_since=timezone.now() - timedelta(hours=1), next_check_at=timezone.now() - timedelta(seconds=1)
    )
    assert reap_stuck_monitors(max_seconds=900) == 1
    assert claim_due_monitors()  # reclaimable again
