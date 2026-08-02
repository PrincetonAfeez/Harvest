"""Integration tests for the Tier 0–3 feature extensions."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from organizations.models import Membership, Organization, OrganizationAPIKey, TenantContext, Workspace
from urls.services import get_or_create_url_asset


@pytest.fixture
def owner(db):
    user = get_user_model().objects.create_user(username="feat", password="pw")
    org = Organization.objects.create(name="Feat", slug="feat")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    return user, org, ws


# ---------- Tier 0: signup / onboarding / SSO / SCIM ----------

@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_signup_creates_org_and_free_plan_and_verifies(db):
    from accounts.models import EmailVerification
    from billing.models import Subscription
    api = APIClient()
    payload = {"email": "new@acme.com", "password": "supersecret", "organization": "Acme", "accept_terms": True}
    # Terms acceptance is mandatory at account creation.
    assert api.post("/api/v1/auth/signup/", {**payload, "accept_terms": False}, format="json").status_code == 400
    resp = api.post("/api/v1/auth/signup/", payload, format="json")
    assert resp.status_code == 201, resp.data
    org = Organization.objects.get(slug=resp.data["organization"]["slug"])
    assert Subscription.objects.get(organization=org).plan.code == "free"
    token = EmailVerification.objects.get(user__username="new@acme.com").token
    assert api.post("/api/v1/auth/verify-email/", {"token": token}, format="json").status_code == 200


def test_onboarding_status(owner):
    user, org, ws = owner
    get_or_create_url_asset(TenantContext(org, ws, user), "https://x.com/")
    api = APIClient(); api.force_authenticate(user=user)
    resp = api.get("/api/v1/auth/onboarding/")
    assert resp.status_code == 200
    assert resp.data["added_url"] is True
    assert "progress" in resp.data


def test_sso_jit_provisioning_with_signed_assertion(owner):
    from accounts.models import SSOConnection
    from accounts.services import sso_login
    from accounts.sso import make_assertion
    user, org, ws = owner
    conn = SSOConnection.objects.create(organization=org, email_domain="acme.io", default_role="analyst",
                                       mode=SSOConnection.Mode.SHARED_SECRET)
    assertion = make_assertion(conn, "someone@acme.io")
    u, o, membership = sso_login("someone@acme.io", assertion=assertion)
    assert o == org and membership.role == "analyst"
    assert Membership.objects.filter(organization=org, user=u).exists()


def test_sso_unsigned_login_is_rejected(owner):
    """Regression: an email alone must never mint a session (auth bypass)."""
    from django.core.exceptions import PermissionDenied

    from accounts.models import SSOConnection
    from accounts.services import sso_login
    user, org, ws = owner
    SSOConnection.objects.create(organization=org, email_domain="acme.io",
                                mode=SSOConnection.Mode.SHARED_SECRET)
    with pytest.raises(PermissionDenied):
        sso_login("attacker@acme.io")  # no assertion
    assert not Membership.objects.filter(organization=org, user__username="attacker@acme.io").exists()


def test_sso_endpoint_rejects_unsigned_by_default(owner):
    from accounts.models import SSOConnection
    user, org, ws = owner
    SSOConnection.objects.create(organization=org, email_domain="acme.io",
                                mode=SSOConnection.Mode.SHARED_SECRET)
    api = APIClient()
    resp = api.post("/api/v1/auth/sso/login/", {"email": "attacker@acme.io"}, format="json")
    assert resp.status_code == 401
    assert resp.data["error"]["code"] == "invalid_assertion"


def test_sso_assertion_tampering_and_replay_rejected(owner):
    from accounts.models import SSOConnection
    from accounts.sso import make_assertion, verify_assertion
    user, org, ws = owner
    conn = SSOConnection.objects.create(organization=org, email_domain="acme.io",
                                mode=SSOConnection.Mode.SHARED_SECRET)
    good = make_assertion(conn, "someone@acme.io")
    assert verify_assertion(conn, "someone@acme.io", good)
    # Assertion minted for one identity cannot be replayed for another.
    assert not verify_assertion(conn, "attacker@acme.io", good)
    # Stale assertions are rejected.
    stale = make_assertion(conn, "someone@acme.io", issued_at=0)
    assert not verify_assertion(conn, "someone@acme.io", stale)


def test_scim_provisioning(owner):
    from accounts.models import ScimToken
    user, org, ws = owner
    _, raw = ScimToken.issue(org)
    api = APIClient()
    resp = api.post("/api/v1/scim/v2/Users/", {"userName": "dir@acme.io"}, format="json",
                    HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert resp.status_code == 201
    assert Membership.objects.filter(organization=org, user__username="dir@acme.io").exists()


# ---------- Tier 1: monitor types ----------

def test_keyword_monitor_classification(owner, monkeypatch):
    from monitoring import services as msvc
    from monitoring.models import HealthMonitor, MonitorCheck
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://x.com/")
    mon = HealthMonitor(organization=org, workspace=ws, url_asset=asset, name="k",
                        monitor_type=HealthMonitor.Type.KEYWORD, keyword="In stock",
                        next_check_at=timezone.now())
    monkeypatch.setattr(msvc, "fetch_url_asset", lambda ctx, a, p=None: SimpleNamespace(
        status_code=200, failure_category="", timing={"total": 0.1}, fetched_body=b"...In stock now..."))
    result, attr, code, fc, dur = msvc.evaluate_monitor(mon, TenantContext(org, ws, user))
    assert result == MonitorCheck.Result.UP
    monkeypatch.setattr(msvc, "fetch_url_asset", lambda ctx, a, p=None: SimpleNamespace(
        status_code=200, failure_category="", timing={"total": 0.1}, fetched_body=b"Sold out"))
    result, *_ = msvc.evaluate_monitor(mon, TenantContext(org, ws, user))
    assert result == MonitorCheck.Result.DOWN


# ---------- Tier 1: notification channels ----------

_hook = {}


class _H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        _hook["body"] = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")


def test_slack_channel_delivery(owner, monkeypatch):
    import json

    from alerts.models import AlertRule, NotificationChannel
    from alerts.services import deliver_for_event
    from fetching import fetcher as fmod
    from fetching.fetcher import ip_is_blocked
    monkeypatch.setattr(fmod, "ip_is_blocked", lambda a: False if a == "127.0.0.1" else ip_is_blocked(a))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _, port = httpd.server_address
    try:
        user, org, ws = owner
        ch = NotificationChannel.objects.create(organization=org, name="s", kind="slack",
                                                config={"url": f"http://127.0.0.1:{port}/hook"})
        AlertRule.objects.create(organization=org, name="r", event_type="URLDown", channel=ch)
        deliver_for_event(org, "URLDown", {"monitor": 1}, dedupe_key="c1")
    finally:
        httpd.shutdown()
    assert json.loads(_hook["body"])["text"].startswith("[Harvest] URLDown")


# ---------- Tier 1: shortlink variants / UTM / QR ----------

def test_link_variants_and_utm_and_qr(owner):
    from shortlinks.models import LinkVariant
    from shortlinks.services import build_utm, create_short_link, pick_destination, qr_svg
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://x.com/")
    link = create_short_link(TenantContext(org, ws, user), asset)
    LinkVariant.objects.create(short_link=link, destination_url="https://a.example/", weight=1, target_device="mobile")
    assert pick_destination(link, device="mobile") == "https://a.example/"
    assert "utm_source=nl" in build_utm("https://x.com/p", source="nl", campaign="spring")
    assert qr_svg("https://x.com/").startswith("<?xml") or qr_svg("https://x.com/").startswith("<svg")


# ---------- Tier 2: tags ----------

def test_tags_api(owner):
    user, org, ws = owner
    api = APIClient(); api.force_authenticate(user=user)
    resp = api.post("/api/v1/tags/", {"name": "prod"}, format="json")
    assert resp.status_code == 201
    assert api.get("/api/v1/tags/").data["results"][0]["name"] == "prod"


# ---------- Tier 3: API IP allowlist ----------

def test_api_ip_allowlist_blocks(owner):
    user, org, ws = owner
    org.api_allowed_cidrs = ["10.0.0.0/8"]
    org.save(update_fields=["api_allowed_cidrs"])
    _, raw = OrganizationAPIKey.issue(org, "k")
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    # From a disallowed IP -> 401
    assert api.get("/api/v1/url-assets/", REMOTE_ADDR="9.9.9.9").status_code == 401
    # From an allowed IP -> 200
    assert api.get("/api/v1/url-assets/", REMOTE_ADDR="10.1.2.3").status_code == 200


# ---------- Tier 3: audit export ----------

def test_audit_export(owner):
    from audit.services import record_audit
    user, org, ws = owner
    record_audit(org, "TestAction", actor=user, reason="x")
    api = APIClient(); api.force_authenticate(user=user)
    resp = api.get("/api/v1/audit-events/export/")
    assert resp.status_code == 200
    assert resp.data["count"] >= 1


# ---------- audit immutability ----------

def test_audit_events_are_append_only(owner):
    from audit.models import AuditEventImmutable
    from audit.services import record_audit
    user, org, ws = owner
    event = record_audit(org, "Thing", actor=user)
    event.event_type = "Tampered"
    with pytest.raises(AuditEventImmutable):
        event.save()
    with pytest.raises(AuditEventImmutable):
        event.delete()


# ---------- tenant export + deletion (GDPR access/erasure) ----------

def test_organization_export_covers_customer_data(owner):
    from organizations.services import export_organization
    user, org, ws = owner
    get_or_create_url_asset(TenantContext(org, ws, user), "https://x.com/")
    data = export_organization(org)
    assert data["organization"]["slug"] == org.slug
    assert len(data["url_assets"]) == 1
    assert data["members"][0]["role"] == "owner"
    for key in ["workspaces", "monitors", "short_links", "usage", "audit_events", "exported_at"]:
        assert key in data


def test_organization_deletion_erases_data_but_leaves_tombstone(owner):
    from audit.models import OrganizationDeletionRecord
    from organizations.models import Organization
    from organizations.services import delete_organization
    from urls.models import URLAsset
    user, org, ws = owner
    get_or_create_url_asset(TenantContext(org, ws, user), "https://x.com/")
    org_id, slug = org.id, org.slug

    delete_organization(org, requested_by=user.username, reason="customer request")

    assert not Organization.objects.filter(id=org_id).exists()
    assert not URLAsset.objects.filter(organization_id=org_id).exists()
    # The proof of erasure must outlive the erased tenant.
    record = OrganizationDeletionRecord.objects.get(organization_id_snapshot=org_id)
    assert record.organization_slug == slug
    assert record.completed_at is not None
    assert record.deleted_counts


def test_delete_endpoint_requires_confirmation_and_owner(owner):
    user, org, ws = owner
    api = APIClient(); api.force_authenticate(user=user)
    resp = api.post("/api/v1/organization/delete_organization/", {}, format="json")
    assert resp.status_code == 400  # confirmation required
    resp = api.post("/api/v1/organization/delete_organization/", {"confirm": org.slug}, format="json")
    assert resp.status_code == 200


# ---------- soft-delete semantics (DL4) ----------

def test_url_asset_delete_is_soft_and_reversible(owner):
    from urls.models import URLAsset
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://x.com/gone")
    api = APIClient(); api.force_authenticate(user=user)

    assert api.delete(f"/api/v1/url-assets/{asset.id}/").status_code == 204
    asset.refresh_from_db()
    assert asset.status == URLAsset.Status.DELETED   # tombstoned, not destroyed
    assert URLAsset.objects.filter(id=asset.id).exists()  # evidence survives

    # Hidden from reads by default, visible on request.
    assert api.get("/api/v1/url-assets/").data["results"] == []
    assert len(api.get("/api/v1/url-assets/?include_deleted=1").data["results"]) == 1

    resp = api.post(f"/api/v1/url-assets/{asset.id}/restore/")
    assert resp.status_code == 200
    asset.refresh_from_db()
    assert asset.status == URLAsset.Status.ACTIVE


def test_soft_deleted_assets_do_not_consume_quota(owner):
    from organizations.models import QuotaPolicy
    from organizations.services import QuotaExceeded, ensure_can_create_url_asset
    from urls.services import soft_delete_url_asset
    user, org, ws = owner
    QuotaPolicy.objects.update_or_create(organization=org, defaults={"max_url_assets": 1})
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://x.com/1")
    with pytest.raises(QuotaExceeded):
        ensure_can_create_url_asset(org)
    soft_delete_url_asset(TenantContext(org, ws, user), asset, actor=user)
    ensure_can_create_url_asset(org)  # freed


def test_soft_delete_is_audited(owner):
    from audit.models import AuditEvent
    from urls.services import soft_delete_url_asset
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://x.com/audited")
    soft_delete_url_asset(TenantContext(org, ws, user), asset, actor=user)
    assert AuditEvent.objects.filter(event_type="URLAssetDeleted", target_id=str(asset.id)).exists()


# ---------- broken-state handling (FE4) ----------

def test_dashboard_ships_htmx_error_handling(owner):
    from django.test import Client
    user, org, ws = owner
    c = Client(); c.force_login(user)
    html = c.get("/").content.decode()
    assert "connection-error" in html          # degraded-state banner present
    assert "htmx-errors.js" in html            # handler script wired


# ---------- uptime history survives retention ----------

def test_uptime_rollup_survives_retention_sweep(owner):
    """Retention deletes raw MonitorChecks; the uptime history behind status pages
    must not vanish with them."""
    from monitoring.models import HealthMonitor, MonitorCheck, MonitorUptimeDay
    from monitoring.services import rollup_uptime
    from ops.tasks import cleanup_expired_artifacts
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://x.com/up")
    mon = HealthMonitor.objects.create(organization=org, workspace=ws, url_asset=asset,
                                       name="m", next_check_at=timezone.now())
    now = timezone.now()
    for i, result in enumerate([MonitorCheck.Result.UP, MonitorCheck.Result.UP,
                               MonitorCheck.Result.DEGRADED, MonitorCheck.Result.DOWN]):
        MonitorCheck.objects.create(organization=org, workspace=ws, monitor=mon,
                                    scheduled_time=now - timezone.timedelta(minutes=i),
                                    result=result, duration_ms=100 + i)

    assert rollup_uptime() >= 1
    day = MonitorUptimeDay.objects.get(monitor=mon, day=now.date())
    assert day.total_checks == 4 and day.up_checks == 2 and day.down_checks == 1
    assert day.uptime_pct == 75.0  # up + degraded count as healthy

    # Age the raw checks past the snapshot window and sweep.
    MonitorCheck.objects.filter(monitor=mon).update(created_at=now - timezone.timedelta(days=999))
    cleanup_expired_artifacts()
    assert not MonitorCheck.objects.filter(monitor=mon).exists()   # raw checks gone
    assert MonitorUptimeDay.objects.filter(monitor=mon).exists()   # history retained


# ---------- queue health alerting ----------

def test_queue_health_flags_failed_jobs(owner):
    from jobs.models import JobRun
    from ops.tasks import monitor_queue_health
    user, org, ws = owner
    JobRun.objects.create(organization=org, workspace=ws, job_type="url_enrichment", status=JobRun.Status.FAILED)
    stats = monitor_queue_health()
    assert stats["failed_jobs"] >= 1 and stats["degraded"] is True
    from audit.models import DomainEvent
    assert DomainEvent.objects.filter(event_type="QueueHealthDegraded").exists()
