"""Tests for round3."""

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Invitation
from alerts.models import AlertDelivery, AlertRule
from alerts.services import deliver_for_event
from feeds.models import FeedSubscription
from feeds.services import claim_due_feeds, reap_stuck_feeds
from organizations.models import Membership, Organization, TenantContext, Workspace
from urls.services import get_or_create_url_asset


@pytest.fixture
def owner(db):
    user = get_user_model().objects.create_user(username="o3", password="pw")
    org = Organization.objects.create(name="O3", slug="o3")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    return user, org, ws


def test_idempotency_key_scoped_per_endpoint(owner):
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://example.com/")
    client = APIClient()
    client.force_authenticate(user=user)
    headers = {"HTTP_IDEMPOTENCY_KEY": "shared-key"}
    r1 = client.post("/api/v1/url-assets/", {"original_url": "https://example.com/"}, format="json", **headers)
    assert r1.status_code in (200, 201)
    # Same key on a different endpoint must NOT return the url-asset response.
    r2 = client.post("/api/v1/short-links/", {"url_asset": asset.id}, format="json", **headers)
    assert r2.status_code == 201
    assert "short_code" in r2.data


def test_feed_reaper_unwedges_subscription(owner):
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://example.com/feed")
    sub = FeedSubscription.objects.create(
        organization=org, workspace=ws, url_asset=asset, next_poll_at=timezone.now() - timezone.timedelta(minutes=1)
    )
    claim_due_feeds()
    sub.refresh_from_db()
    assert sub.in_progress is True
    assert claim_due_feeds() == []  # wedged
    FeedSubscription.objects.filter(id=sub.id).update(in_progress_since=timezone.now() - timezone.timedelta(hours=1))
    assert reap_stuck_feeds(max_seconds=1800) == 1
    assert sub.id in claim_due_feeds()


def test_invitation_create_and_accept(owner):
    user, org, ws = owner
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post("/api/v1/invitations/", {"email": "new@example.com", "role": "analyst"}, format="json")
    assert resp.status_code == 201, resp.data
    token = resp.data["token"]
    assert token
    # Token must not appear on list/retrieve.
    listed = client.get("/api/v1/invitations/")
    assert listed.status_code == 200
    rows = listed.data["results"] if isinstance(listed.data, dict) and "results" in listed.data else listed.data
    assert all(row.get("token") in (None, "") for row in rows)

    invitee = get_user_model().objects.create_user(
        username="new@example.com", email="new@example.com", password="pw"
    )
    client2 = APIClient()
    client2.force_authenticate(user=invitee)
    accept = client2.post("/api/v1/invitations/accept/", {"token": token}, format="json")
    assert accept.status_code == 200, accept.data
    assert Membership.objects.filter(user=invitee, organization=org, role="analyst").exists()


def test_viewer_cannot_invite(owner):
    user, org, ws = owner
    viewer = get_user_model().objects.create_user(username="v3", password="pw")
    Membership.objects.create(organization=org, user=viewer, role=Membership.Role.VIEWER)
    client = APIClient()
    client.force_authenticate(user=viewer)
    resp = client.post("/api/v1/invitations/", {"email": "x@example.com"}, format="json")
    assert resp.status_code == 403


def test_alert_delivery_deduped_on_redelivery(owner):
    user, org, ws = owner
    AlertRule.objects.create(organization=org, name="r", event_type="TestEvent", destination="ops@example.com")
    deliver_for_event(org, "TestEvent", {"x": 1}, dedupe_key="outbox-1")
    deliver_for_event(org, "TestEvent", {"x": 1}, dedupe_key="outbox-1")  # redelivery
    assert AlertDelivery.objects.filter(event_type="TestEvent").count() == 1


def test_invitation_issue_helper(owner):
    user, org, ws = owner
    inv = Invitation.issue(org, "a@b.com", role="admin", invited_by=user)
    assert inv.is_valid
    assert inv.token
