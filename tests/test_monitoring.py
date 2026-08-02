"""Tests for monitoring."""

from types import SimpleNamespace

from django.utils import timezone

from monitoring.models import HealthMonitor, MonitorCheck
from monitoring.services import run_monitor_check
from organizations.models import TenantContext
from urls.services import get_or_create_url_asset


def test_monitor_check_occurrence_identity_dedupes_redelivery(monkeypatch, tenant):
    user, organization, workspace = tenant
    asset, _ = get_or_create_url_asset(TenantContext(organization, workspace, user), "https://example.com/")
    monitor = HealthMonitor.objects.create(
        organization=organization,
        workspace=workspace,
        url_asset=asset,
        name="Example",
        next_check_at=timezone.now(),
        in_progress=True,
    )
    scheduled_time = timezone.now().replace(microsecond=0)

    def fake_fetch(ctx, url_asset, policy=None):
        return SimpleNamespace(status_code=200, failure_category="", timing={"total": 0.04})

    monkeypatch.setattr("monitoring.services.fetch_url_asset", fake_fetch)

    first = run_monitor_check(monitor.id, scheduled_time.isoformat())
    second = run_monitor_check(monitor.id, scheduled_time.isoformat())

    assert first.id == second.id
    assert MonitorCheck.objects.filter(monitor=monitor, scheduled_time=scheduled_time).count() == 1
