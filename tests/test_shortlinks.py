"""Tests for shortlinks."""

from django.urls import reverse

from organizations.models import TenantContext
from shortlinks.models import ShortLink
from shortlinks.services import create_short_link, screen_destination
from urls.services import get_or_create_url_asset


def test_shortlink_flags_suspicious_destination(tenant):
    user, organization, workspace = tenant
    asset, _ = get_or_create_url_asset(TenantContext(organization, workspace, user), "https://phishing.example/login")

    link = create_short_link(TenantContext(organization, workspace, user), asset)

    assert screen_destination(asset.normalized_url) == "flagged"
    assert link.require_interstitial is True


def test_flagged_shortlink_uses_interstitial(client, tenant):
    user, organization, workspace = tenant
    asset, _ = get_or_create_url_asset(TenantContext(organization, workspace, user), "https://evil.example/login")
    link = create_short_link(TenantContext(organization, workspace, user), asset)

    response = client.get(reverse("shortlink-redirect", args=[link.short_code]))

    assert response.status_code == 200
    assert b"Review destination" in response.content


def test_disabled_shortlink_returns_gone(client, tenant):
    user, organization, workspace = tenant
    asset, _ = get_or_create_url_asset(TenantContext(organization, workspace, user), "https://example.com/")
    link = create_short_link(TenantContext(organization, workspace, user), asset)
    link.status = ShortLink.Status.DISABLED
    link.save(update_fields=["status"])

    response = client.get(reverse("shortlink-redirect", args=[link.short_code]))

    assert response.status_code == 410
