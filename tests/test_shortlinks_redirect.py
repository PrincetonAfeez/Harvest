"""Short-link redirect path and supporting helpers."""
from datetime import timedelta

import pytest
from django.http import HttpResponseGone, HttpResponseNotFound, HttpResponseRedirect
from django.test import RequestFactory, override_settings
from django.utils import timezone

from organizations.models import TenantContext
from shortlinks.models import AbuseReport, LinkVariant, ShortLink
from shortlinks.redirect import _country_from_request, _device_from_ua, perform_short_link_redirect
from shortlinks.services import (
    build_utm,
    claim_click_slot,
    generate_code,
    is_bot_user_agent,
    payload_click_limit_reached,
    payload_is_expired,
    pick_destination,
    report_abuse,
    resolve_short_link,
    screen_destination,
    takedown_link,
)
from urls.services import get_or_create_url_asset


@pytest.fixture
def link(owner):
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://dest.example/path")
    from shortlinks.services import create_short_link

    return create_short_link(TenantContext(org, ws, user), asset), org, user, ws


def test_perform_short_link_redirect_active(link):
    sl, org, user, ws = link
    request = RequestFactory().get(f"/r/{sl.short_code}/", HTTP_USER_AGENT="Mozilla/5.0")
    resp = perform_short_link_redirect(request, sl.short_code)
    assert isinstance(resp, HttpResponseRedirect)
    assert resp.url == sl.destination_url_snapshot
    assert resp.status_code == sl.redirect_status


def test_perform_short_link_redirect_expired(link):
    sl, org, user, ws = link
    ShortLink.objects.filter(id=sl.id).update(expires_at=timezone.now() - timedelta(hours=1))
    from shortlinks.services import invalidate_cache

    invalidate_cache(sl.short_code)
    request = RequestFactory().get(f"/r/{sl.short_code}/")
    resp = perform_short_link_redirect(request, sl.short_code)
    assert isinstance(resp, HttpResponseGone)


def test_perform_short_link_redirect_max_clicks(link):
    sl, org, user, ws = link
    ShortLink.objects.filter(id=sl.id).update(max_clicks=1, click_count=1)
    from shortlinks.services import invalidate_cache

    invalidate_cache(sl.short_code)
    request = RequestFactory().get(f"/r/{sl.short_code}/")
    resp = perform_short_link_redirect(request, sl.short_code)
    assert isinstance(resp, HttpResponseGone)


def test_perform_short_link_redirect_invalid_scheme(link):
    sl, org, user, ws = link
    from django.core.cache import cache

    from shortlinks.services import cache_key, invalidate_cache

    # Screening flags non-http(s) destinations as blocked (410) when the link row exists.
    ShortLink.objects.filter(id=sl.id).update(destination_url_snapshot="javascript:alert(1)")
    invalidate_cache(sl.short_code)
    request = RequestFactory().get(f"/r/{sl.short_code}/")
    assert isinstance(perform_short_link_redirect(request, sl.short_code), HttpResponseGone)

    # Without a DB row, screening is skipped and an invalid scheme yields 404.
    payload = resolve_short_link(sl.short_code)
    payload["destination"] = "ftp://files.example/x"
    cache.set(cache_key(sl.short_code), payload, timeout=3600)
    ShortLink.objects.filter(id=sl.id).delete()
    resp = perform_short_link_redirect(RequestFactory().get(f"/r/{sl.short_code}/"), sl.short_code)
    assert isinstance(resp, HttpResponseNotFound)


def test_perform_short_link_redirect_head_skips_click_claim(link):
    sl, org, user, ws = link
    ShortLink.objects.filter(id=sl.id).update(max_clicks=5, click_count=0)
    from shortlinks.services import invalidate_cache

    invalidate_cache(sl.short_code)
    request = RequestFactory().head(f"/r/{sl.short_code}/", HTTP_USER_AGENT="Mozilla/5.0")
    resp = perform_short_link_redirect(request, sl.short_code)
    assert isinstance(resp, HttpResponseRedirect)
    sl.refresh_from_db()
    assert sl.click_count == 0


def test_device_from_ua():
    assert _device_from_ua("iPad") == "tablet"
    assert _device_from_ua("iPhone Mobile") == "mobile"
    assert _device_from_ua("Mozilla/5.0 Windows") == "desktop"


@override_settings(HARVEST_TRUSTED_PROXY_COUNT=0)
def test_country_from_request_untrusted():
    request = RequestFactory().get("/", HTTP_CF_IPCOUNTRY="US")
    assert _country_from_request(request) == ""


@override_settings(HARVEST_TRUSTED_PROXY_COUNT=1)
def test_country_from_request_trusted():
    request = RequestFactory().get("/", HTTP_CF_IPCOUNTRY="us")
    assert _country_from_request(request) == "US"
    request = RequestFactory().get("/", HTTP_X_COUNTRY_CODE="XX")
    assert _country_from_request(request) == ""


def test_resolve_payload_expiry_and_claim(link):
    sl, org, user, ws = link
    payload = resolve_short_link(sl.short_code)
    assert payload["id"] == sl.id
    assert payload_is_expired(payload) is False

    expired_payload = {**payload, "expires_at": (timezone.now() - timedelta(minutes=1)).isoformat()}
    assert payload_is_expired(expired_payload) is True

    ShortLink.objects.filter(id=sl.id).update(max_clicks=2, click_count=2)
    assert payload_click_limit_reached({**payload, "max_clicks": 2}) is True

    ShortLink.objects.filter(id=sl.id).update(max_clicks=3, click_count=0, status=ShortLink.Status.ACTIVE)
    assert claim_click_slot(sl.id) is True
    sl.refresh_from_db()
    assert sl.click_count == 1
    assert claim_click_slot(999999) is False


def test_build_utm_screen_takedown_abuse_bot_pick_generate(link):
    sl, org, user, ws = link
    utm = build_utm("https://dest.example/x", source="news", medium="email", campaign="spring")
    assert "utm_source=news" in utm
    assert "utm_medium=email" in utm
    assert "utm_campaign=spring" in utm

    assert screen_destination("https://bit.ly/abc", org) == "flagged"
    assert screen_destination("https://evil-phishing.example/", org) == "flagged"
    assert screen_destination("https://clean.example/ok", org) == "clean"
    assert screen_destination("ftp://files.example/x", org) == "flagged"

    takedown_link(sl)
    sl.refresh_from_db()
    assert sl.status == ShortLink.Status.DISABLED

    sl.status = ShortLink.Status.ACTIVE
    sl.save(update_fields=["status"])
    report = report_abuse(sl.short_code, "spam", "reporter@example.com")
    assert isinstance(report, AbuseReport)
    assert report.reason == "spam"
    assert report_abuse("nope", "x") is None

    assert is_bot_user_agent("Googlebot/2.1") is True
    assert is_bot_user_agent("Mozilla/5.0 Safari") is False

    ShortLink.objects.filter(id=sl.id).update(has_variants=True)
    sl.refresh_from_db()
    LinkVariant.objects.create(
        short_link=sl,
        destination_url="https://mobile.example/",
        weight=10,
        target_device=LinkVariant.Device.MOBILE,
    )
    LinkVariant.objects.create(
        short_link=sl,
        destination_url="https://desktop.example/",
        weight=10,
        target_device=LinkVariant.Device.DESKTOP,
    )
    assert pick_destination(sl, device="mobile") == "https://mobile.example/"

    code = generate_code(9)
    assert len(code) == 9
    assert code.isalnum()
