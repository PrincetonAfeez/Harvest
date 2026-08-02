"""Cover Celery task wrappers and remaining thin API/view surfaces."""
import pytest
from django.test import RequestFactory
from django.utils import timezone
from rest_framework.test import APIClient

from organizations.models import TenantContext
from shortlinks.services import create_short_link
from statuspages.models import StatusPage
from urls.services import get_or_create_url_asset


@pytest.fixture
def link(owner):
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://example.com/task-api")
    return create_short_link(TenantContext(org, ws, user), asset), user, org, ws


def test_alerts_retry_task_wrapper(monkeypatch):
    from alerts import tasks

    monkeypatch.setattr(tasks, "retry_failed_deliveries", lambda: 7)
    assert tasks.retry_failed_alert_deliveries() == 7


def test_analytics_rollup_task_wrapper(monkeypatch):
    from analytics import tasks

    monkeypatch.setattr(tasks, "rollup_clicks", lambda: 3)
    assert tasks.rollup_clicks_task() == 3


def test_billing_task_wrappers_respect_flag(monkeypatch, settings):
    from billing import tasks

    settings.HARVEST_FEATURE_FLAGS = {**getattr(settings, "HARVEST_FEATURE_FLAGS", {}), "billing": False}
    assert tasks.run_billing_cycle() == 0
    assert tasks.retry_past_due() == 0
    assert tasks.reap_stuck_charging() == 0

    settings.HARVEST_FEATURE_FLAGS["billing"] = True
    monkeypatch.setattr(tasks.services, "run_billing_cycle", lambda: 1)
    monkeypatch.setattr(tasks.services, "retry_past_due", lambda: 2)
    monkeypatch.setattr(tasks.services, "reap_stuck_charging", lambda: 3)
    assert tasks.run_billing_cycle() == 1
    assert tasks.retry_past_due() == 2
    assert tasks.reap_stuck_charging() == 3


def test_reports_dispatch_task(monkeypatch):
    from reports import tasks

    monkeypatch.setattr(tasks, "claim_due_reports", lambda: [])
    assert tasks.dispatch_due_reports() == 0


@pytest.mark.parametrize(
    "module_path,attr",
    [
        ("alerts.tasks", "retry_failed_alert_deliveries"),
        ("analytics.tasks", "rollup_clicks_task"),
        ("billing.tasks", "run_billing_cycle"),
        ("billing.tasks", "retry_past_due"),
        ("billing.tasks", "reap_stuck_charging"),
        ("reports.tasks", "dispatch_due_reports"),
    ],
)
def test_celery_tasks_are_callable(module_path, attr, settings, db):
    import importlib

    settings.HARVEST_FEATURE_FLAGS = {**getattr(settings, "HARVEST_FEATURE_FLAGS", {}), "billing": True}
    mod = importlib.import_module(module_path)
    result = getattr(mod, attr)()
    assert isinstance(result, int)


def test_link_variant_api_create_update(link):
    short, user, org, ws = link
    client = APIClient()
    client.force_authenticate(user=user)
    created = client.post(
        "/api/v1/link-variants/",
        {
            "short_link": short.id,
            "destination_url": "https://example.com/variant",
            "weight": 2,
            "target_device": "mobile",
        },
        format="json",
    )
    assert created.status_code == 201, created.data
    vid = created.data["id"]
    short.refresh_from_db()
    assert short.has_variants is True
    patched = client.patch(f"/api/v1/link-variants/{vid}/", {"weight": 5}, format="json")
    assert patched.status_code == 200
    assert patched.data["weight"] == 5


def test_link_variant_rejects_foreign_short_link(owner_pair, link):
    short, _, _, _ = link
    user, _, org_b, _, _ = owner_pair
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        "/api/v1/link-variants/",
        {"short_link": short.id, "destination_url": "https://example.com/x", "weight": 1},
        format="json",
        HTTP_X_ORGANIZATION_ID=str(org_b.id),
    )
    assert resp.status_code == 400


def test_status_page_component_api(owner):
    user, org, ws = owner
    from monitoring.models import HealthMonitor

    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://example.com/sp")
    monitor = HealthMonitor.objects.create(
        organization=org,
        workspace=ws,
        url_asset=asset,
        name="sp-m",
        next_check_at=timezone.now(),
    )
    page = StatusPage.objects.create(organization=org, name="P", slug="p-comp", is_public=False)
    client = APIClient()
    client.force_authenticate(user=user)
    created = client.post(
        "/api/v1/status-page-components/",
        {"status_page": page.id, "name": "API", "monitor": monitor.id},
        format="json",
    )
    assert created.status_code == 201, created.data
    cid = created.data["id"]
    patched = client.patch(f"/api/v1/status-page-components/{cid}/", {"name": "API-2"}, format="json")
    assert patched.status_code == 200
    assert patched.data["name"] == "API-2"


def test_status_page_list_create(owner):
    user, org, ws = owner
    client = APIClient()
    client.force_authenticate(user=user)
    created = client.post(
        "/api/v1/status-pages/",
        {"name": "Public?", "slug": "pub-q", "is_public": False},
        format="json",
    )
    assert created.status_code == 201
    listed = client.get("/api/v1/status-pages/")
    assert listed.status_code == 200
    rows = listed.data["results"] if isinstance(listed.data, dict) else listed.data
    assert any(row["slug"] == "pub-q" for row in rows)


def test_redirect_short_link_view(link):
    short, user, org, ws = link
    factory = RequestFactory()
    from shortlinks.views import redirect_short_link

    req = factory.get(f"/r/{short.short_code}/")
    resp = redirect_short_link(req, short.short_code)
    assert resp.status_code in (302, 301, 307, 308)


def test_report_abuse_view(link):
    short, user, org, ws = link
    from django.test import Client

    from shortlinks.services import report_abuse

    # Exercise the service path directly (view is CSRF-protected).
    report = report_abuse(short.short_code, reason="phishing", reporter_email="a@b.com")
    assert report is not None
    factory = RequestFactory()
    from shortlinks.views import report_abuse_view

    get_resp = report_abuse_view(factory.get(f"/r/{short.short_code}/report/"), short.short_code)
    assert get_resp.status_code == 200
    # Unknown code via service
    assert report_abuse("nosuchcode", reason="x") is None
    _ = Client  # keep import for future CSRF-enabled e2e


def test_shortlink_qr_and_utm_actions(link):
    short, user, org, ws = link
    client = APIClient()
    client.force_authenticate(user=user)
    utm = client.post(
        f"/api/v1/short-links/{short.id}/utm/",
        {"source": "newsletter", "medium": "email", "campaign": "spring"},
        format="json",
    )
    assert utm.status_code == 200
    assert "url" in utm.data
    qr = client.get(f"/api/v1/short-links/{short.id}/qr/")
    assert qr.status_code in (200, 501)
