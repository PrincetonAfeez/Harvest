"""Tests for tenancy api."""

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from organizations.models import (
    Membership,
    Organization,
    OrganizationAPIKey,
    TenantContext,
    Workspace,
)
from urls.services import get_or_create_url_asset


@pytest.fixture
def two_orgs(db):
    user = get_user_model().objects.create_user(username="a", password="pw")
    org1 = Organization.objects.create(name="Org1", slug="org1")
    org2 = Organization.objects.create(name="Org2", slug="org2")
    ws1 = Workspace.objects.create(organization=org1, name="w1", slug="w1")
    ws2 = Workspace.objects.create(organization=org2, name="w2", slug="w2")
    Membership.objects.create(organization=org1, user=user, role=Membership.Role.OWNER)
    return user, org1, ws1, org2, ws2


def test_api_key_cannot_see_other_org_assets(two_orgs):
    user, org1, ws1, org2, ws2 = two_orgs
    get_or_create_url_asset(TenantContext(org2, ws2, None), "https://foreign.example/")
    key, raw = OrganizationAPIKey.issue(org1, "k")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    resp = client.get("/api/v1/url-assets/")
    assert resp.status_code == 200
    assert resp.data["results"] == []


def test_viewer_cannot_mutate(two_orgs):
    user, org1, ws1, org2, ws2 = two_orgs
    viewer = get_user_model().objects.create_user(username="v", password="pw")
    Membership.objects.create(organization=org1, user=viewer, role=Membership.Role.VIEWER)
    client = APIClient()
    client.force_authenticate(user=viewer)
    resp = client.post("/api/v1/url-assets/", {"original_url": "https://example.com/"}, format="json")
    assert resp.status_code == 403


def test_owner_can_create_asset(two_orgs):
    user, org1, ws1, org2, ws2 = two_orgs
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post("/api/v1/url-assets/", {"original_url": "https://example.com/"}, format="json")
    assert resp.status_code == 201


def test_missing_url_asset_returns_400_not_500(two_orgs):
    user, org1, ws1, org2, ws2 = two_orgs
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post("/api/v1/short-links/", {}, format="json")
    assert resp.status_code == 400
