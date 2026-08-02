"""Tests for round2."""

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from feeds.models import FeedSubscription
from monitoring.models import HealthMonitor
from organizations.models import (
    Membership,
    Organization,
    QuotaPolicy,
    TenantContext,
    Workspace,
)
from organizations.services import QuotaExceeded, ensure_daily_fetch_budget, record_usage
from sitemaps.models import SitemapSubscription
from urls.services import get_or_create_url_asset


@pytest.fixture
def owner(db):
    user = get_user_model().objects.create_user(username="o", password="pw")
    org = Organization.objects.create(name="O", slug="o")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    return user, org, ws


def _asset(org, ws, user, url="https://example.com/"):
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), url)
    return asset


def test_create_monitor_without_internal_fields(owner):
    user, org, ws = owner
    asset = _asset(org, ws, user)
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post("/api/v1/monitors/", {"url_asset": asset.id, "name": "m"}, format="json")
    assert resp.status_code == 201, resp.data
    assert HealthMonitor.objects.filter(id=resp.data["id"]).exists()
    assert resp.data["next_check_at"] is not None


def test_create_feed_without_next_poll_at(owner):
    user, org, ws = owner
    asset = _asset(org, ws, user)
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        "/api/v1/feeds/", {"url_asset": asset.id, "workspace": ws.id}, format="json"
    )
    assert resp.status_code == 201, resp.data
    assert FeedSubscription.objects.filter(id=resp.data["id"]).exists()


def test_create_sitemap_without_next_poll_at(owner):
    user, org, ws = owner
    asset = _asset(org, ws, user)
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        "/api/v1/sitemaps/", {"url_asset": asset.id, "workspace": ws.id}, format="json"
    )
    assert resp.status_code == 201, resp.data
    assert SitemapSubscription.objects.filter(id=resp.data["id"]).exists()


def test_incident_cannot_be_created_via_api(owner):
    user, org, ws = owner
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post("/api/v1/incidents/", {"title": "x"}, format="json")
    assert resp.status_code == 405


def test_daily_fetch_budget_enforced(owner):
    user, org, ws = owner
    QuotaPolicy.objects.create(organization=org, max_daily_fetches=1)
    record_usage(org, "fetches", 1, ws)
    with pytest.raises(QuotaExceeded):
        ensure_daily_fetch_budget(org)


def test_fetch_blocked_when_over_budget(owner, monkeypatch):
    user, org, ws = owner
    QuotaPolicy.objects.create(organization=org, max_daily_fetches=0)
    asset = _asset(org, ws, user)
    from fetching.models import FetchSnapshot
    from fetching.services import fetch_url_asset

    snapshot = fetch_url_asset(TenantContext(org, ws, user), asset)
    assert snapshot.failure_category == FetchSnapshot.FailureCategory.POLICY_BLOCK
    assert "limit" in snapshot.failure_detail.lower()
