"""Billing API, SimulatedGateway, charge/reap helpers."""

import pytest
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from billing import services
from billing.gateway import ChargeResult, SimulatedGateway, get_gateway
from billing.models import Invoice, Plan, Subscription
from billing.plans import ensure_default_plans


@pytest.fixture
def plans(db):
    ensure_default_plans()
    return Plan.objects.all()


@pytest.fixture
def billing_client(api_client, plans):
    client, user, org, ws = api_client
    services.ensure_free_subscription(org)
    return client, user, org, ws


# ---------------------------------------------------------------------------
# SubscriptionViewSet
# ---------------------------------------------------------------------------


def test_subscription_list_returns_free_plan(billing_client):
    client, user, org, ws = billing_client
    resp = client.get("/api/v1/subscription/")
    assert resp.status_code == 200
    assert resp.data["plan"]["code"] == "free"
    assert resp.data["status"] in {
        Subscription.Status.ACTIVE,
        Subscription.Status.TRIALING,
    }


def test_change_plan_owner_success(billing_client):
    client, user, org, ws = billing_client
    resp = client.post("/api/v1/subscription/change_plan/", {"plan": "pro"}, format="json")
    assert resp.status_code == 200
    assert resp.data["plan"]["code"] == "pro"
    org.subscription.refresh_from_db()
    assert org.subscription.plan.code == "pro"


def test_change_plan_unknown_plan(billing_client):
    client, *_ = billing_client
    resp = client.post("/api/v1/subscription/change_plan/", {"plan": "nope"}, format="json")
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "invalid_plan"


def test_cancel_subscription(billing_client):
    client, user, org, ws = billing_client
    resp = client.post("/api/v1/subscription/cancel/", {"at_period_end": True}, format="json")
    assert resp.status_code == 200
    assert resp.data["cancel_at_period_end"] is True
    org.subscription.refresh_from_db()
    assert org.subscription.cancel_at_period_end is True


def test_payment_method_attach(billing_client):
    client, user, org, ws = billing_client
    resp = client.post(
        "/api/v1/subscription/payment_method/",
        {"brand": "mastercard", "last4": "4444", "token": "tok_ok"},
        format="json",
    )
    assert resp.status_code == 201
    assert resp.data["brand"] == "mastercard"
    assert resp.data["last4"] == "4444"
    assert resp.data["is_default"] is True


@override_settings(HARVEST_FEATURE_FLAGS={"billing": False})
@pytest.mark.parametrize("path", ["change_plan", "cancel", "payment_method"])
def test_billing_flag_off_returns_503(billing_client, path):
    client, *_ = billing_client
    body = {"plan": "pro"} if path == "change_plan" else {}
    if path == "payment_method":
        body = {"brand": "visa", "last4": "4242"}
    resp = client.post(f"/api/v1/subscription/{path}/", body, format="json")
    assert resp.status_code == 503
    assert resp.data["error"]["code"] == "feature_disabled"


def test_viewer_forbidden_on_change_plan(viewer, plans):
    user, org, ws = viewer
    services.ensure_free_subscription(org)
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post("/api/v1/subscription/change_plan/", {"plan": "pro"}, format="json")
    assert resp.status_code == 403
    # Viewers are blocked by OrganizationScopedPermission before the view body.
    assert resp.data["error"]["code"] in {"forbidden", "permission_denied"}


def test_analyst_forbidden_on_change_plan(analyst, plans):
    user, org, ws = analyst
    services.ensure_free_subscription(org)
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post("/api/v1/subscription/change_plan/", {"plan": "pro"}, format="json")
    assert resp.status_code == 403


def test_viewer_forbidden_on_cancel(viewer, plans):
    user, org, ws = viewer
    services.ensure_free_subscription(org)
    client = APIClient()
    client.force_authenticate(user=user)
    assert client.post("/api/v1/subscription/cancel/", {}, format="json").status_code == 403


def test_invoice_list_scoped(owner_pair, plans):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    sub_a = services.ensure_free_subscription(org_a)
    sub_b = services.ensure_free_subscription(org_b)
    now = timezone.now()
    inv_a = Invoice.objects.create(
        organization=org_a,
        subscription=sub_a,
        number="INV-A-1",
        period_start=now,
        period_end=now + timezone.timedelta(days=30),
        total_cents=0,
        status=Invoice.Status.OPEN,
    )
    Invoice.objects.create(
        organization=org_b,
        subscription=sub_b,
        number="INV-B-1",
        period_start=now,
        period_end=now + timezone.timedelta(days=30),
        total_cents=100,
        status=Invoice.Status.OPEN,
    )
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.get("/api/v1/invoices/", HTTP_X_ORGANIZATION_ID=str(org_a.id))
    assert resp.status_code == 200
    ids = {row["id"] for row in resp.data["results"]}
    assert inv_a.id in ids
    assert all(row["organization"] == org_a.id for row in resp.data["results"])


# ---------------------------------------------------------------------------
# SimulatedGateway + get_gateway
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "token,success,error",
    [
        ("declined_card", False, "card_declined"),
        ("tok_declined", False, "card_declined"),
        ("insufficient_funds", False, "insufficient_funds"),
        ("card_insufficient", False, "insufficient_funds"),
        ("good_card", True, ""),
        ("", True, ""),
        ("tok_ok_123", True, ""),
    ],
)
def test_simulated_gateway_outcomes(token, success, error):
    gw = SimulatedGateway()
    result = gw.charge(token, 1000, "usd")
    assert isinstance(result, ChargeResult)
    assert result.success is success
    assert result.error == error
    if success:
        assert result.reference.startswith("sim_")
    else:
        assert result.reference == ""


def test_simulated_gateway_idempotency_key_deterministic():
    gw = SimulatedGateway()
    key = "inv-abc-12345678901234567890"
    a = gw.charge("good", 500, idempotency_key=key)
    b = gw.charge("good", 500, idempotency_key=key)
    assert a.success and b.success
    assert a.reference == b.reference
    assert a.reference == f"sim_{key[:24]}"


def test_simulated_gateway_without_idem_key_varies():
    gw = SimulatedGateway()
    refs = {gw.charge("good", 100).reference for _ in range(5)}
    assert len(refs) >= 2


@override_settings(IS_PRODUCTION=True)
def test_simulated_gateway_forbidden_in_production():
    with pytest.raises(RuntimeError, match="must not run in production"):
        SimulatedGateway()


def test_get_gateway_loads_simulated():
    gw = get_gateway()
    assert isinstance(gw, SimulatedGateway)


@override_settings(HARVEST_PAYMENT_GATEWAY="billing.gateway.SimulatedGateway")
def test_get_gateway_import_string():
    assert isinstance(get_gateway(), SimulatedGateway)


# ---------------------------------------------------------------------------
# charge_invoice / reap_stuck_charging
# ---------------------------------------------------------------------------


def test_charge_invoice_zero_total(billing_client):
    client, user, org, ws = billing_client
    sub = org.subscription
    now = timezone.now()
    inv = Invoice.objects.create(
        organization=org,
        subscription=sub,
        number="INV-ZERO",
        period_start=now,
        period_end=now + timezone.timedelta(days=30),
        total_cents=0,
        status=Invoice.Status.OPEN,
    )
    assert services.charge_invoice(inv) is True
    inv.refresh_from_db()
    assert inv.status == Invoice.Status.PAID
    assert inv.paid_at is not None


def test_reap_stuck_charging(billing_client):
    client, user, org, ws = billing_client
    sub = org.subscription
    now = timezone.now()
    stuck = Invoice.objects.create(
        organization=org,
        subscription=sub,
        number="INV-STUCK",
        period_start=now,
        period_end=now + timezone.timedelta(days=30),
        total_cents=2900,
        status=Invoice.Status.CHARGING,
        attempts=1,
    )
    Invoice.objects.filter(pk=stuck.pk).update(
        updated_at=now - timezone.timedelta(hours=2),
    )
    n = services.reap_stuck_charging(max_age_seconds=900)
    assert n == 1
    stuck.refresh_from_db()
    assert stuck.status == Invoice.Status.OPEN


def test_reap_stuck_charging_ignores_fresh(billing_client):
    client, user, org, ws = billing_client
    sub = org.subscription
    now = timezone.now()
    Invoice.objects.create(
        organization=org,
        subscription=sub,
        number="INV-FRESH",
        period_start=now,
        period_end=now + timezone.timedelta(days=30),
        total_cents=100,
        status=Invoice.Status.CHARGING,
    )
    assert services.reap_stuck_charging(max_age_seconds=900) == 0
