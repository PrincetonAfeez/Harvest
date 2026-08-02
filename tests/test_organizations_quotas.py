"""Organization tenancy helpers and quota enforcement."""
import pytest
from django.core.exceptions import PermissionDenied
from django.db.models import Sum
from django.utils import timezone

from monitoring.models import HealthMonitor
from organizations.models import QuotaPolicy, UsageLedger
from organizations.services import (
    FETCH_BYTE_RESERVE,
    QuotaExceeded,
    ensure_can_create_monitor,
    ensure_can_create_short_link,
    ensure_can_create_url_asset,
    ensure_daily_fetch_budget,
    export_organization,
    organization_for_user,
    record_usage,
    refund_fetch_reservation,
    require_mutation_role,
    settle_fetch_bytes,
    workspace_for_user,
)
from shortlinks.services import create_short_link
from urls.services import get_or_create_url_asset


def _ctx(user, org, ws):
    from organizations.models import TenantContext

    return TenantContext(org, ws, user)


def test_ensure_can_create_url_asset_monitor_short_link(owner):
    user, org, ws = owner
    QuotaPolicy.objects.create(organization=org, max_url_assets=1, max_monitors=1, max_short_links=1)
    asset, _ = get_or_create_url_asset(_ctx(user, org, ws), "https://quota.example/1")
    with pytest.raises(QuotaExceeded) as exc:
        ensure_can_create_url_asset(org)
    assert exc.value.dimension == "max_url_assets"

    HealthMonitor.objects.create(
        organization=org, workspace=ws, url_asset=asset, name="m", next_check_at=timezone.now()
    )
    with pytest.raises(QuotaExceeded) as exc:
        ensure_can_create_monitor(org)
    assert exc.value.dimension == "max_monitors"

    create_short_link(_ctx(user, org, ws), asset)
    with pytest.raises(QuotaExceeded) as exc:
        ensure_can_create_short_link(org)
    assert exc.value.dimension == "max_short_links"


def test_daily_fetch_budget_reserve_refund_settle(owner):
    user, org, ws = owner
    QuotaPolicy.objects.create(
        organization=org, max_daily_fetches=2, max_daily_bytes=FETCH_BYTE_RESERVE * 2
    )
    ensure_daily_fetch_budget(org, ws)
    assert UsageLedger.objects.filter(organization=org, metric="fetches").first().quantity == 1
    reserved = UsageLedger.objects.filter(organization=org, metric="bytes_reserved").first()
    assert reserved.quantity == FETCH_BYTE_RESERVE

    refund_fetch_reservation(org, ws)
    assert (
        UsageLedger.objects.filter(organization=org, metric="fetches", occurred_on=timezone.localdate())
        .aggregate(t=Sum("quantity"))["t"]
        == 0
    )

    ensure_daily_fetch_budget(org, ws)
    settle_fetch_bytes(org, 1234, ws)
    assert (
        UsageLedger.objects.filter(organization=org, metric="bytes_reserved")
        .aggregate(t=Sum("quantity"))["t"]
        == 0
    )
    assert (
        UsageLedger.objects.filter(organization=org, metric="bytes_fetched")
        .aggregate(t=Sum("quantity"))["t"]
        == 1234
    )


def test_daily_fetch_budget_exceeded(owner):
    user, org, ws = owner
    QuotaPolicy.objects.create(organization=org, max_daily_fetches=1)
    ensure_daily_fetch_budget(org, ws)
    with pytest.raises(QuotaExceeded) as exc:
        ensure_daily_fetch_budget(org, ws)
    assert exc.value.dimension == "max_daily_fetches"


def test_organization_for_user_multi_org_requires_id(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    with pytest.raises(PermissionDenied, match="X-Organization-Id"):
        organization_for_user(user)
    assert organization_for_user(user, org_a.id) == org_a
    assert organization_for_user(user, org_b.id) == org_b


def test_workspace_for_user_and_require_mutation_role(owner, viewer):
    user, org, ws = owner
    assert workspace_for_user(user, ws.id, organization=org) == ws
    assert workspace_for_user(user, organization=org) == ws
    require_mutation_role(user, org)

    v_user, v_org, v_ws = viewer
    with pytest.raises(PermissionDenied):
        require_mutation_role(v_user, v_org)


def test_export_organization_and_record_usage_sum(owner):
    user, org, ws = owner
    record_usage(org, "urls_submitted", 2, ws)
    record_usage(org, "urls_submitted", 3, ws)
    total = (
        UsageLedger.objects.filter(organization=org, metric="urls_submitted").aggregate(t=Sum("quantity"))["t"]
    )
    assert total == 5

    bundle = export_organization(org)
    assert bundle["organization"]["id"] == org.id
    assert bundle["organization"]["slug"] == org.slug
    assert any(row["metric"] == "urls_submitted" for row in bundle["usage"])
    assert "exported_at" in bundle
    assert "url_assets" in bundle
    assert "audit_events" in bundle


def test_quota_exceeded_dimension_attribute():
    exc = QuotaExceeded("max_monitors")
    assert exc.dimension == "max_monitors"
    assert "max_monitors" in str(exc)
    custom = QuotaExceeded("max_daily_bytes", "nope")
    assert custom.dimension == "max_daily_bytes"
    assert str(custom) == "nope"
