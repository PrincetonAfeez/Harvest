"""Coverage for the statuspages app: services, public page, and SVG badge."""
import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from monitoring.models import HealthMonitor, MonitorCheck
from organizations.models import Organization, TenantContext, Workspace
from statuspages.models import StatusPage, StatusPageComponent
from statuspages.services import component_state, page_summary, uptime_percentage
from urls.services import get_or_create_url_asset


def _make_tenant():
    user = get_user_model().objects.create_user(username="sp", password="pw")
    org = Organization.objects.create(name="SP", slug="sp")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    return user, org, ws


def _make_monitor(org, ws, user, url):
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), url)
    return HealthMonitor.objects.create(
        organization=org, workspace=ws, url_asset=asset, name="m", next_check_at=timezone.now()
    )


def _check(monitor, result, when):
    return MonitorCheck.objects.create(
        organization=monitor.organization,
        workspace=monitor.workspace,
        monitor=monitor,
        scheduled_time=when,
        result=result,
    )


def test_uptime_percentage_math(db):
    user, org, ws = _make_tenant()
    monitor = _make_monitor(org, ws, user, "https://sp.example/a")
    now = timezone.now()
    # UP + DEGRADED count as healthy; DOWN does not -> 2 of 3 -> 66.67%.
    _check(monitor, MonitorCheck.Result.UP, now)
    _check(monitor, MonitorCheck.Result.DEGRADED, now - timezone.timedelta(minutes=5))
    _check(monitor, MonitorCheck.Result.DOWN, now - timezone.timedelta(minutes=10))
    assert uptime_percentage(monitor) == pytest.approx(66.67, abs=0.01)

    # Checks older than the window are ignored.
    _check(monitor, MonitorCheck.Result.DOWN, now - timezone.timedelta(days=120))
    assert uptime_percentage(monitor, days=90) == pytest.approx(66.67, abs=0.01)


def test_uptime_percentage_no_checks_is_full(db):
    user, org, ws = _make_tenant()
    monitor = _make_monitor(org, ws, user, "https://sp.example/b")
    assert uptime_percentage(monitor) == 100.0


@pytest.mark.parametrize(
    "result,expected",
    [
        (MonitorCheck.Result.UP, "operational"),
        (MonitorCheck.Result.DEGRADED, "degraded"),
        (MonitorCheck.Result.DOWN, "down"),
        (MonitorCheck.Result.TIMEOUT, "down"),
    ],
)
def test_component_state_mapping(db, result, expected):
    user, org, ws = _make_tenant()
    monitor = _make_monitor(org, ws, user, f"https://sp.example/{result}")
    now = timezone.now()
    # An older UP check must not shadow the latest result.
    _check(monitor, MonitorCheck.Result.UP, now - timezone.timedelta(minutes=10))
    _check(monitor, result, now)
    page = StatusPage.objects.create(organization=org, name="P", slug=f"p-{result}")
    component = StatusPageComponent.objects.create(status_page=page, name="C", monitor=monitor)
    state = component_state(component)
    assert state == {"name": "C", "status": expected, "monitor_id": monitor.id}


def test_component_state_unknown_without_monitor_or_checks(db):
    user, org, ws = _make_tenant()
    page = StatusPage.objects.create(organization=org, name="P", slug="p-unknown")
    no_monitor = StatusPageComponent.objects.create(status_page=page, name="NoMon", monitor=None)
    assert component_state(no_monitor)["status"] == "unknown"

    monitor = _make_monitor(org, ws, user, "https://sp.example/nochecks")
    no_checks = StatusPageComponent.objects.create(status_page=page, name="NoChecks", monitor=monitor)
    assert component_state(no_checks)["status"] == "unknown"


def test_public_page_renders(db):
    user, org, ws = _make_tenant()
    monitor = _make_monitor(org, ws, user, "https://sp.example/page")
    _check(monitor, MonitorCheck.Result.UP, timezone.now())
    page = StatusPage.objects.create(
        organization=org, name="Acme Status", slug="acme-status", is_public=True
    )
    StatusPageComponent.objects.create(status_page=page, name="API", monitor=monitor)

    resp = Client().get(reverse("statuspage-public", args=[page.slug]))
    assert resp.status_code == 200
    assert b"Acme Status" in resp.content


def test_badge_returns_svg(db):
    user, org, ws = _make_tenant()
    monitor = _make_monitor(org, ws, user, "https://sp.example/badge")
    _check(monitor, MonitorCheck.Result.UP, timezone.now())
    page = StatusPage.objects.create(organization=org, name="B", slug="badge-page", is_public=True)
    StatusPageComponent.objects.create(status_page=page, name="Web", monitor=monitor)

    resp = Client().get(reverse("statuspage-badge", args=[page.slug]))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "image/svg+xml"
    assert b"<svg" in resp.content
    assert b"operational" in resp.content


def test_non_public_page_is_404(db):
    user, org, ws = _make_tenant()
    StatusPage.objects.create(organization=org, name="Hidden", slug="hidden", is_public=False)
    resp = Client().get(reverse("statuspage-public", args=["hidden"]))
    assert resp.status_code == 404


def test_page_summary_overall_and_uptime(db):
    user, org, ws = _make_tenant()
    monitor = _make_monitor(org, ws, user, "https://sp.example/summary")
    _check(monitor, MonitorCheck.Result.DOWN, timezone.now())
    page = StatusPage.objects.create(
        organization=org, name="Sum", slug="sum-page", is_public=True, show_uptime=True
    )
    StatusPageComponent.objects.create(status_page=page, name="API", monitor=monitor)

    summary = page_summary(page)
    assert summary["overall_status"] == "down"
    assert summary["status_page"] == page
    assert len(summary["components"]) == 1
    assert summary["components"][0]["status"] == "down"
    assert "monitor_id" not in summary["components"][0]  # stripped for public pages
    assert summary["components"][0]["uptime"] is not None
    assert summary["show_uptime"] is True


def test_status_page_viewset_create(api_client):
    client, user, org, ws = api_client
    resp = client.post(
        "/api/v1/status-pages/",
        {
            "name": "Acme Status",
            "slug": "acme-api-status",
            "description": "Public status",
            "is_public": True,
            "show_uptime": True,
        },
        format="json",
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["organization"] == org.id
    assert data["slug"] == "acme-api-status"
    assert StatusPage.objects.filter(id=data["id"], organization=org).exists()
