"""Regression tests for Round 3 findings R3-01–R3-21 (Critical/High + key Mediums)."""
import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Invitation
from accounts.services import scim_provision_user
from analytics.services import top_stats
from billing.models import Invoice, Plan, Subscription
from billing.services import charge_invoice, ensure_free_subscription
from customdomains.models import CustomDomain
from fetching.fetcher import FetchPolicyError, resolve_and_validate
from organizations.models import Membership, Organization, TenantContext, Workspace
from reports.models import ScheduledReport
from shortlinks.models import LinkVariant, ShortLink
from shortlinks.services import create_short_link, pick_destination
from urls.services import get_or_create_url_asset


@pytest.fixture
def owner_pair(db):
    User = get_user_model()
    user = User.objects.create_user(username="r3@x.com", email="r3@x.com", password="pw")
    org_a = Organization.objects.create(name="R3A", slug="r3a")
    org_b = Organization.objects.create(name="R3B", slug="r3b")
    ws_a = Workspace.objects.create(organization=org_a, name="w", slug="w")
    ws_b = Workspace.objects.create(organization=org_b, name="w", slug="w")
    Membership.objects.create(organization=org_a, user=user, role=Membership.Role.OWNER)
    Membership.objects.create(organization=org_b, user=user, role=Membership.Role.OWNER)
    return user, org_a, org_b, ws_a, ws_b


@pytest.fixture
def owner(db):
    User = get_user_model()
    user = User.objects.create_user(username="r3o@x.com", email="r3o@x.com", password="pw")
    org = Organization.objects.create(name="R3O", slug="r3o")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    return user, org, ws


def test_r3_01_verified_domain_rename_resets_dns(owner):
    user, org, ws = owner
    cd = CustomDomain.objects.create(
        organization=org,
        domain="attacker.test",
        dns_status=CustomDomain.DNSStatus.VERIFIED,
        verified_at=timezone.now(),
    )
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.patch(
        f"/api/v1/custom-domains/{cd.id}/",
        {"domain": "victim.com"},
        format="json",
    )
    assert resp.status_code == 200
    cd.refresh_from_db()
    assert cd.domain == "victim.com"
    assert cd.dns_status == CustomDomain.DNSStatus.PENDING
    assert cd.verified_at is None


def test_r3_02_shortlink_patch_cannot_hijack_destination_or_status(owner):
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://example.com/")
    link = create_short_link(TenantContext(org, ws, user), asset)
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.patch(
        f"/api/v1/short-links/{link.id}/",
        {
            "destination_url_snapshot": "https://evil.example/phish",
            "status": "active",
            "click_count": 0,
            "short_code": "stolen1",
        },
        format="json",
    )
    assert resp.status_code == 200
    link.refresh_from_db()
    assert link.destination_url_snapshot == "https://example.com/"
    assert link.short_code != "stolen1"
    assert link.click_count == 0

    resp2 = client.patch(
        f"/api/v1/short-links/{link.id}/",
        {"destination_url": "https://example.org/ok"},
        format="json",
    )
    assert resp2.status_code == 200
    link.refresh_from_db()
    assert link.destination_url_snapshot == "https://example.org/ok"
    assert link.screening_status == "clean"


def test_r3_03_charge_invoice_uses_charging_state(owner):
    user, org, ws = owner
    sub = ensure_free_subscription(org)
    plan = Plan.objects.create(code="paid-r3", name="Paid", price_cents=1000, is_public=True)
    sub.plan = plan
    sub.save(update_fields=["plan", "updated_at"])
    inv = Invoice.objects.create(
        organization=org,
        subscription=sub,
        number="INV-R3-1",
        period_start=timezone.now(),
        period_end=timezone.now(),
        total_cents=500,
        status=Invoice.Status.OPEN,
    )
    # Without a payment method, claim should fail without leaving CHARGING stuck... 
    # With PM, success path clears CHARGING → PAID.
    from billing.models import PaymentMethod

    PaymentMethod.objects.create(organization=org, brand="visa", last4="4242", token="tok_ok", is_default=True)
    assert charge_invoice(inv) is True
    inv.refresh_from_db()
    assert inv.status == Invoice.Status.PAID

    inv2 = Invoice.objects.create(
        organization=org,
        subscription=sub,
        number="INV-R3-2",
        period_start=timezone.now() + timezone.timedelta(days=30),
        period_end=timezone.now() + timezone.timedelta(days=60),
        total_cents=500,
        status=Invoice.Status.CHARGING,
    )
    assert charge_invoice(inv2) is False
    inv2.refresh_from_db()
    assert inv2.status == Invoice.Status.CHARGING


def test_r3_04_web_multi_org_session(owner_pair, client):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    client.force_login(user)
    resp = client.get("/")
    assert resp.status_code == 200
    assert org_a.name.encode() in resp.content or org_b.name.encode() in resp.content
    resp2 = client.post("/org/switch/", {"organization_id": str(org_b.id)})
    assert resp2.status_code in (302, 200)
    resp3 = client.get("/")
    assert resp3.status_code == 200
    assert org_b.name.encode() in resp3.content


def test_r3_05_country_variants_and_geo_stub_flag(owner):
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://example.com/")
    link = create_short_link(TenantContext(org, ws, user), asset)
    LinkVariant.objects.create(
        short_link=link,
        destination_url="https://example.com/de",
        target_country="DE",
        weight=10,
    )
    link.has_variants = True
    link.save(update_fields=["has_variants", "updated_at"])
    assert pick_destination(link, device="desktop", country="DE") == "https://example.com/de"
    stats = top_stats(org)
    assert stats.get("by_country_is_stub") is True


def test_r3_06_idempotency_body_mismatch(owner):
    user, org, ws = owner
    client = APIClient()
    client.force_authenticate(user=user)
    headers = {"HTTP_IDEMPOTENCY_KEY": "r3-idem"}
    r1 = client.post(
        "/api/v1/url-assets/",
        {"original_url": "https://example.com/a"},
        format="json",
        **headers,
    )
    assert r1.status_code in (200, 201)
    r2 = client.post(
        "/api/v1/url-assets/",
        {"original_url": "https://example.com/b"},
        format="json",
        **headers,
    )
    assert r2.status_code == 422
    assert r2.data["error"]["code"] == "idempotency_body_mismatch"


def test_r3_09_next_run_at_not_writable(owner):
    user, org, ws = owner
    report = ScheduledReport.objects.create(
        organization=org,
        name="r",
        report_type="usage",
        cadence="daily",
        recipients="a@b.com",
        next_run_at=timezone.now() + timezone.timedelta(days=7),
    )
    client = APIClient()
    client.force_authenticate(user=user)
    far = (timezone.now() + timezone.timedelta(days=365)).isoformat()
    resp = client.patch(
        f"/api/v1/scheduled-reports/{report.id}/",
        {"next_run_at": far},
        format="json",
    )
    assert resp.status_code == 200
    report.refresh_from_db()
    assert report.next_run_at < timezone.now() + timezone.timedelta(days=30)


def test_r3_10_monitor_workspace_stays_synced(owner):
    user, org, ws = owner
    ws2 = Workspace.objects.create(organization=org, name="w2", slug="w2")
    asset1, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://example.com/1")
    asset2, _ = get_or_create_url_asset(TenantContext(org, ws2, user), "https://example.com/2")
    client = APIClient()
    client.force_authenticate(user=user)
    create = client.post(
        "/api/v1/monitors/",
        {"name": "m", "url_asset": asset1.id, "monitor_type": "http"},
        format="json",
    )
    assert create.status_code == 201
    mid = create.data["id"]
    assert create.data["workspace"] == ws.id
    patch = client.patch(
        f"/api/v1/monitors/{mid}/",
        {"url_asset": asset2.id},
        format="json",
    )
    assert patch.status_code == 200
    assert patch.data["workspace"] == ws2.id


def test_r3_13_invite_reissue_and_scim_role_sync(owner):
    user, org, ws = owner
    inv = Invitation.issue(org, "re@x.com", role="viewer", invited_by=user)
    first_token = inv.raw_token
    inv2 = Invitation.issue(org, "re@x.com", role="admin", invited_by=user)
    assert inv2.id == inv.id
    assert inv2.role == "admin"
    assert inv2.raw_token != first_token

    m = scim_provision_user(org, "scim@x.com", active=True, role="viewer")
    assert m.role == "viewer"
    m2 = scim_provision_user(org, "scim@x.com", active=True, role="analyst")
    assert m2.id == m.id
    assert m2.role == "analyst"


def test_r3_18_numeric_ip_host_rejected():
    with pytest.raises(FetchPolicyError):
        resolve_and_validate("2130706433", 80)
    with pytest.raises(FetchPolicyError):
        resolve_and_validate("127.0.0.1", 80)
