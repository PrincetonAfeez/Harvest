"""Tests for billing."""

import pytest
from django.utils import timezone

from billing import services
from billing.models import Invoice, Plan, Subscription
from billing.plans import ensure_default_plans, free_plan
from organizations.models import Organization
from organizations.services import quota_policy_for, record_usage


@pytest.fixture
def org(db):
    ensure_default_plans()
    return Organization.objects.create(name="Biz", slug="biz")


def test_default_plans_seeded(db):
    ensure_default_plans()
    assert {"free", "pro", "business"}.issubset(set(Plan.objects.values_list("code", flat=True)))
    assert ensure_default_plans() == []  # idempotent


def test_free_subscription_applies_quota(org):
    sub = services.ensure_free_subscription(org)
    assert sub.plan.code == "free"
    policy = quota_policy_for(org)
    assert policy.max_monitors == 5  # free plan limit applied


def test_subscribe_to_pro_starts_trial_and_raises_quota(org):
    pro = Plan.objects.get(code="pro")
    sub = services.subscribe(org, pro)
    assert sub.status == Subscription.Status.TRIALING
    assert sub.trial_end is not None
    assert quota_policy_for(org).max_monitors == 100


def test_billing_cycle_charges_and_advances(org):
    pro = Plan.objects.get(code="pro")
    sub = services.subscribe(org, pro)
    services.attach_payment_method(org, token="good_card")
    # Force the period to have ended.
    Subscription.objects.filter(id=sub.id).update(current_period_end=timezone.now() - timezone.timedelta(minutes=1))
    assert services.run_billing_cycle() == 1
    sub.refresh_from_db()
    assert sub.status == Subscription.Status.ACTIVE
    inv = Invoice.objects.get(organization=org)
    assert inv.status == Invoice.Status.PAID
    assert sub.current_period_end > timezone.now()


def test_declined_card_marks_past_due(org):
    pro = Plan.objects.get(code="pro")
    sub = services.subscribe(org, pro)
    services.attach_payment_method(org, token="declined_card")
    Subscription.objects.filter(id=sub.id).update(current_period_end=timezone.now() - timezone.timedelta(minutes=1))
    services.run_billing_cycle()
    sub.refresh_from_db()
    assert sub.status == Subscription.Status.PAST_DUE
    inv = Invoice.objects.filter(organization=org).first()
    assert inv.status in {Invoice.Status.OPEN, Invoice.Status.UNCOLLECTIBLE}


def test_recovery_on_retry(org):
    pro = Plan.objects.get(code="pro")
    sub = services.subscribe(org, pro)
    services.attach_payment_method(org, token="declined_card")
    Subscription.objects.filter(id=sub.id).update(current_period_end=timezone.now() - timezone.timedelta(minutes=1))
    services.run_billing_cycle()
    # Customer fixes their card; dunning retries succeed.
    services.attach_payment_method(org, token="good_card")
    services.retry_past_due()
    sub.refresh_from_db()
    assert sub.status == Subscription.Status.ACTIVE


def test_metered_overage_billed(org):
    pro = Plan.objects.get(code="pro")  # overage_prices fetches=1, cap max_daily_fetches=25000
    services.subscribe(org, pro)
    # Simulate usage above the included cap.
    record_usage(org, "fetches", 25010)
    overage, lines = services.compute_overage_cents(org, pro)
    assert overage == 10  # 10 fetches over * 1 cent
    assert lines and lines[0]["metric"] == "fetches"


def test_free_plan_helper(db):
    assert free_plan().code == "free"


def test_plans_endpoint_is_public(org):
    from rest_framework.test import APIClient

    from organizations.models import OrganizationAPIKey
    # Unauthenticated (public pricing page)
    assert APIClient().get("/api/v1/plans/").status_code == 200
    # API-key auth (AnonymousUser) must also work
    _, raw = OrganizationAPIKey.issue(org, "k")
    api = APIClient(); api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    resp = api.get("/api/v1/plans/")
    assert resp.status_code == 200
    assert any(p["code"] == "pro" for p in resp.data["results"])
