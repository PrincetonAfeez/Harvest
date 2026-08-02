"""Staff support console actions and auth gates."""

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from jobs.models import JobRun
from monitoring.models import HealthMonitor
from organizations.models import TenantContext
from shortlinks.models import ShortLink
from shortlinks.services import create_short_link
from urls.services import get_or_create_url_asset


def _staff_client():
    staff = get_user_model().objects.create_user(
        username="staff@ex.com",
        email="staff@ex.com",
        password="pw",
        is_staff=True,
    )
    client = Client()
    client.force_login(staff)
    return client, staff


def _plain_client(user):
    client = Client()
    client.force_login(user)
    return client


def _monitor(tenant):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://support-mon.example/")
    return HealthMonitor.objects.create(
        organization=org,
        workspace=ws,
        url_asset=asset,
        name="support-m",
        next_check_at=timezone.now(),
    )


# ---------------------------------------------------------------------------
# Console
# ---------------------------------------------------------------------------


def test_console_200_for_staff(db):
    client, _ = _staff_client()
    assert client.get(reverse("support-console")).status_code == 200


def test_console_non_staff_redirects(tenant):
    user, *_ = tenant
    client = _plain_client(user)
    resp = client.get(reverse("support-console"))
    assert resp.status_code in (302, 403)


def test_console_anonymous_redirects(db):
    resp = Client().get(reverse("support-console"))
    assert resp.status_code in (302, 403)


# ---------------------------------------------------------------------------
# Pause / resume monitor
# ---------------------------------------------------------------------------


def test_staff_pause_monitor(tenant):
    mon = _monitor(tenant)
    client, _ = _staff_client()
    resp = client.post(reverse("support-pause-monitor", args=[mon.id]), {"reason": "abuse"})
    assert resp.status_code == 200
    data = json.loads(resp.content)
    assert data["status"] == "paused"
    mon.refresh_from_db()
    assert mon.status == HealthMonitor.Status.PAUSED


def test_staff_resume_monitor(tenant):
    mon = _monitor(tenant)
    mon.status = HealthMonitor.Status.PAUSED
    mon.save(update_fields=["status"])
    client, _ = _staff_client()
    resp = client.post(reverse("support-resume-monitor", args=[mon.id]), {"reason": "cleared"})
    assert resp.status_code == 200
    assert json.loads(resp.content)["status"] == "active"
    mon.refresh_from_db()
    assert mon.status == HealthMonitor.Status.ACTIVE


@pytest.mark.parametrize(
    "view_name",
    ["support-pause-monitor", "support-resume-monitor"],
)
def test_pause_resume_missing_reason_400(tenant, view_name):
    mon = _monitor(tenant)
    client, _ = _staff_client()
    resp = client.post(reverse(view_name, args=[mon.id]), {})
    assert resp.status_code == 400


def test_non_staff_cannot_pause(tenant):
    mon = _monitor(tenant)
    user, *_ = tenant
    resp = _plain_client(user).post(
        reverse("support-pause-monitor", args=[mon.id]),
        {"reason": "nope"},
    )
    assert resp.status_code in (302, 403)
    mon.refresh_from_db()
    assert mon.status == HealthMonitor.Status.ACTIVE


# ---------------------------------------------------------------------------
# Suspend / unsuspend org
# ---------------------------------------------------------------------------


def test_staff_suspend_and_unsuspend_org(tenant):
    user, org, ws = tenant
    client, _ = _staff_client()
    resp = client.post(reverse("support-suspend-org", args=[org.id]), {"reason": "fraud"})
    assert resp.status_code == 200
    org.refresh_from_db()
    assert org.is_suspended is True

    resp = client.post(reverse("support-unsuspend-org", args=[org.id]), {"reason": "appeal"})
    assert resp.status_code == 200
    org.refresh_from_db()
    assert org.is_suspended is False


@pytest.mark.parametrize(
    "view_name",
    ["support-suspend-org", "support-unsuspend-org"],
)
def test_suspend_missing_reason_400(tenant, view_name):
    _, org, _ = tenant
    client, _ = _staff_client()
    assert client.post(reverse(view_name, args=[org.id]), {}).status_code == 400


def test_non_staff_cannot_suspend(tenant):
    user, org, ws = tenant
    resp = _plain_client(user).post(
        reverse("support-suspend-org", args=[org.id]),
        {"reason": "nope"},
    )
    assert resp.status_code in (302, 403)
    org.refresh_from_db()
    assert org.is_suspended is False


# ---------------------------------------------------------------------------
# Retry job
# ---------------------------------------------------------------------------


def test_staff_retry_failed_enrichment(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://retry.example/")
    job = JobRun.objects.create(
        organization=org,
        workspace=ws,
        job_type="url_enrichment",
        target_type="URLAsset",
        target_id=str(asset.id),
        status=JobRun.Status.FAILED,
        error="boom",
    )
    delayed = {"args": None}

    def fake_delay(job_id, asset_id):
        delayed["args"] = (job_id, asset_id)

    monkeypatch.setattr("support.views.enrich_url_asset.delay", fake_delay)
    client, _ = _staff_client()
    resp = client.post(reverse("support-retry-job", args=[job.id]), {"reason": "ops"})
    assert resp.status_code == 200
    assert json.loads(resp.content)["status"] == "queued"
    job.refresh_from_db()
    assert job.status == JobRun.Status.QUEUED
    assert delayed["args"] == (job.id, asset.id)


def test_retry_missing_reason_400(tenant):
    user, org, ws = tenant
    job = JobRun.objects.create(
        organization=org,
        workspace=ws,
        job_type="url_enrichment",
        target_id="1",
        status=JobRun.Status.FAILED,
    )
    client, _ = _staff_client()
    assert client.post(reverse("support-retry-job", args=[job.id]), {}).status_code == 400


def test_retry_non_enrichment_400(tenant):
    user, org, ws = tenant
    job = JobRun.objects.create(
        organization=org,
        workspace=ws,
        job_type="feed_poll",
        target_id="1",
        status=JobRun.Status.FAILED,
    )
    client, _ = _staff_client()
    resp = client.post(reverse("support-retry-job", args=[job.id]), {"reason": "ops"})
    assert resp.status_code == 400
    assert b"url_enrichment" in resp.content


def test_retry_non_failed_400(tenant):
    user, org, ws = tenant
    job = JobRun.objects.create(
        organization=org,
        workspace=ws,
        job_type="url_enrichment",
        target_id="1",
        status=JobRun.Status.SUCCEEDED,
    )
    client, _ = _staff_client()
    resp = client.post(reverse("support-retry-job", args=[job.id]), {"reason": "ops"})
    assert resp.status_code == 400


def test_non_staff_cannot_retry(tenant):
    user, org, ws = tenant
    job = JobRun.objects.create(
        organization=org,
        workspace=ws,
        job_type="url_enrichment",
        target_id="1",
        status=JobRun.Status.FAILED,
    )
    resp = _plain_client(user).post(
        reverse("support-retry-job", args=[job.id]),
        {"reason": "ops"},
    )
    assert resp.status_code in (302, 403)


# ---------------------------------------------------------------------------
# Takedown short link
# ---------------------------------------------------------------------------


def test_staff_takedown_short_link(tenant):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://link.example/")
    link = create_short_link(TenantContext(org, ws, user), asset)
    client, _ = _staff_client()
    resp = client.post(reverse("support-takedown-shortlink", args=[link.id]), {"reason": "malware"})
    assert resp.status_code == 200
    assert json.loads(resp.content)["status"] == "disabled"
    link.refresh_from_db()
    assert link.status == ShortLink.Status.DISABLED


def test_takedown_missing_reason_400(tenant):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://link2.example/")
    link = create_short_link(TenantContext(org, ws, user), asset)
    client, _ = _staff_client()
    assert client.post(reverse("support-takedown-shortlink", args=[link.id]), {}).status_code == 400


def test_non_staff_cannot_takedown(tenant):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://link3.example/")
    link = create_short_link(TenantContext(org, ws, user), asset)
    resp = _plain_client(user).post(
        reverse("support-takedown-shortlink", args=[link.id]),
        {"reason": "nope"},
    )
    assert resp.status_code in (302, 403)
    link.refresh_from_db()
    assert link.status == ShortLink.Status.ACTIVE
