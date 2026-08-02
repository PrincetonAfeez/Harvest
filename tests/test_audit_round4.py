"""Regression tests for Round 4 findings R4-01–R4-20 (Critical/High focus)."""
import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.services import scim_provision_user
from billing.models import Invoice, PaymentMethod, Plan
from billing.services import charge_invoice, ensure_free_subscription, reap_stuck_charging
from customdomains.models import CustomDomain
from customdomains.services import assert_domain_claimable
from django.db import transaction
from organizations.models import Membership, Organization, Workspace


@pytest.fixture
def owner(db):
    User = get_user_model()
    user = User.objects.create_user(username="r4o@x.com", email="r4o@x.com", password="pw")
    org = Organization.objects.create(name="R4O", slug="r4o")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    return user, org, ws


@pytest.fixture
def owner_pair(db):
    User = get_user_model()
    user = User.objects.create_user(username="r4m@x.com", email="r4m@x.com", password="pw")
    org_a = Organization.objects.create(name="R4A", slug="r4a")
    org_b = Organization.objects.create(name="R4B", slug="r4b")
    ws_a = Workspace.objects.create(organization=org_a, name="w", slug="w")
    ws_b = Workspace.objects.create(organization=org_b, name="w", slug="w")
    Membership.objects.create(organization=org_a, user=user, role=Membership.Role.OWNER)
    Membership.objects.create(organization=org_b, user=user, role=Membership.Role.OWNER)
    return user, org_a, org_b, ws_a, ws_b


def test_r4_01_reap_stuck_charging(owner):
    user, org, ws = owner
    sub = ensure_free_subscription(org)
    inv = Invoice.objects.create(
        organization=org,
        subscription=sub,
        number="INV-R4-STUCK",
        period_start=timezone.now(),
        period_end=timezone.now(),
        total_cents=100,
        status=Invoice.Status.CHARGING,
    )
    Invoice.objects.filter(pk=inv.pk).update(updated_at=timezone.now() - timezone.timedelta(hours=1))
    assert reap_stuck_charging(max_age_seconds=60) == 1
    inv.refresh_from_db()
    assert inv.status == Invoice.Status.OPEN


def test_r4_01_gateway_exception_releases_charging(owner, monkeypatch):
    user, org, ws = owner
    sub = ensure_free_subscription(org)
    PaymentMethod.objects.create(organization=org, brand="visa", last4="4242", token="tok", is_default=True)
    inv = Invoice.objects.create(
        organization=org,
        subscription=sub,
        number="INV-R4-EX",
        period_start=timezone.now(),
        period_end=timezone.now(),
        total_cents=100,
        status=Invoice.Status.OPEN,
    )

    class Boom:
        def charge(self, *a, **k):
            raise RuntimeError("gateway down")

    monkeypatch.setattr("billing.services.get_gateway", lambda: Boom())
    with pytest.raises(RuntimeError):
        charge_invoice(inv)
    inv.refresh_from_db()
    assert inv.status == Invoice.Status.OPEN


def test_r4_02_org_switch_rejects_protocol_relative(owner_pair, client):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    client.force_login(user)
    resp = client.post(
        "/org/switch/",
        {"organization_id": str(org_b.id), "next": "//evil.example/phish"},
    )
    assert resp.status_code == 302
    assert resp["Location"] == "/" or resp.url.endswith("/")
    assert "evil" not in (resp.get("Location") or resp.url)


def test_r4_03_inactive_verified_not_reclaimable(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    CustomDomain.objects.create(
        organization=org_a,
        domain="held.example",
        dns_status=CustomDomain.DNSStatus.VERIFIED,
        verified_at=timezone.now(),
        is_active=False,
    )
    with transaction.atomic():
        with pytest.raises(ValueError, match="verified"):
            assert_domain_claimable(org_b, "held.example")


def test_r4_04_scim_cannot_demote_admin(db):
    User = get_user_model()
    org = Organization.objects.create(name="SC4", slug="sc4")
    admin = User.objects.create_user(username="ad@sc4.com", email="ad@sc4.com", password="pw")
    Membership.objects.create(organization=org, user=admin, role=Membership.Role.ADMIN)
    with pytest.raises(ValueError, match="admin"):
        scim_provision_user(org, "ad@sc4.com", active=True, role="viewer")


def test_r4_05_idempotency_lock_released_on_validation_error(owner):
    user, org, ws = owner
    client = APIClient()
    client.force_authenticate(user=user)
    headers = {"HTTP_IDEMPOTENCY_KEY": "r4-lock"}
    # Invalid URL should fail validation but not hold the lock for a successful retry.
    bad = client.post(
        "/api/v1/url-assets/",
        {"original_url": "not-a-url"},
        format="json",
        **headers,
    )
    assert bad.status_code == 400
    ok = client.post(
        "/api/v1/url-assets/",
        {"original_url": "https://example.com/r4"},
        format="json",
        **headers,
    )
    assert ok.status_code in (200, 201)


def test_r4_06_same_org_domain_upsert_not_duplicate(owner):
    user, org, ws = owner
    client = APIClient()
    client.force_authenticate(user=user)
    r1 = client.post("/api/v1/custom-domains/", {"domain": "once.example"}, format="json")
    assert r1.status_code == 201
    r2 = client.post("/api/v1/custom-domains/", {"domain": "once.example"}, format="json")
    assert r2.status_code == 200
    assert CustomDomain.objects.filter(organization=org, domain="once.example").count() == 1
