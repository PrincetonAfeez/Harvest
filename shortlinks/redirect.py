"""Shared short-link redirect helper used by apex /r/ and custom-domain hosts."""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

from django.http import (
    HttpResponse,
    HttpResponseGone,
    HttpResponseNotFound,
    HttpResponseRedirect,
)
from django.shortcuts import render

from harvest.netutils import client_ip

from .models import ShortLink
from .services import (
    claim_click_slot,
    is_bot_user_agent,
    payload_click_limit_reached,
    payload_is_expired,
    pick_destination,
    resolve_short_link,
    screen_destination,
)
from .tasks import record_click_task

logger = logging.getLogger("harvest.shortlinks")

_REDIRECT_RATE_WINDOW = 60  # seconds


def _redirect_rate_limited(request) -> bool:
    """Per-IP soft limit on public redirects (cache-backed; edge L7 still recommended)."""
    from django.conf import settings
    from django.core.cache import cache

    limit = int(getattr(settings, "HARVEST_REDIRECT_RATE_PER_MIN", 120) or 0)
    if limit <= 0:
        return False
    ip = client_ip(request) or "unknown"
    key = f"redirect-throttle:ip:{ip}"
    try:
        added = cache.add(key, 1, timeout=_REDIRECT_RATE_WINDOW)
        if not added:
            count = cache.incr(key)
        else:
            count = 1
    except ValueError:
        cache.set(key, 1, timeout=_REDIRECT_RATE_WINDOW)
        count = 1
    return count > limit


def _device_from_ua(ua: str) -> str:
    low = ua.lower()
    if "ipad" in low or "tablet" in low:
        return "tablet"
    if "mobi" in low or "iphone" in low or "android" in low:
        return "mobile"
    return "desktop"


def _country_from_request(request) -> str:
    """Best-effort ISO country for variant targeting (trusted edge headers only)."""
    from django.conf import settings

    # Without a trusted proxy hop count, geo headers are client-spoofable — ignore them.
    if int(getattr(settings, "HARVEST_TRUSTED_PROXY_COUNT", 0) or 0) <= 0:
        return ""
    for header in ("HTTP_CF_IPCOUNTRY", "HTTP_X_COUNTRY_CODE", "HTTP_CLOUDFRONT_VIEWER_COUNTRY"):
        value = (request.META.get(header) or "").strip().upper()
        if len(value) == 2 and value.isalpha() and value != "XX":
            return value
    return ""


def perform_short_link_redirect(request, short_code: str, *, organization_id: int | None = None):
    """Resolve and redirect a short link.

    When ``organization_id`` is set (custom-domain path), the link must belong
    to that organization or the request 404s.
    """
    if _redirect_rate_limited(request):
        return HttpResponse("rate limited", status=429)
    payload = resolve_short_link(short_code)
    if not payload:
        return HttpResponseNotFound("Unknown short link.")
    if organization_id is not None and payload.get("organization_id") != organization_id:
        return HttpResponseNotFound("Unknown short link.")
    if payload["status"] != ShortLink.Status.ACTIVE or payload_is_expired(payload):
        return HttpResponseGone("This short link is no longer available.")
    if payload_click_limit_reached(payload):
        return HttpResponseGone("This short link has reached its click limit.")

    if payload["require_interstitial"] and request.GET.get("continue") != "1":
        link = ShortLink.objects.filter(id=payload["id"]).first()
        if link is None:
            return HttpResponseNotFound("Unknown short link.")
        return render(request, "shortlinks/interstitial.html", {"link": link})

    ua = request.META.get("HTTP_USER_AGENT", "")
    country = _country_from_request(request)

    # Resolve + validate destination BEFORE claiming a max_clicks slot.
    destination = payload["destination"]
    link = ShortLink.objects.filter(id=payload["id"]).select_related("organization").first()
    if link is not None:
        if payload.get("has_variants"):
            destination = pick_destination(link, device=_device_from_ua(ua), country=country)
        # Re-screen primary/chosen destination at click time.
        if screen_destination(destination, link.organization) == "flagged":
            destination = link.destination_url_snapshot
            if link.require_interstitial and request.GET.get("continue") != "1":
                return render(request, "shortlinks/interstitial.html", {"link": link})
            if screen_destination(destination, link.organization) == "flagged":
                return HttpResponseGone("This short link destination is blocked.")
    if urlsplit(destination).scheme not in {"http", "https"}:
        return HttpResponseNotFound("Invalid destination.")

    skip_increment = False
    # Enforce max_clicks for all non-HEAD hits (including bot UAs) so caps cannot be bypassed.
    if request.method != "HEAD" and payload.get("max_clicks"):
        if not claim_click_slot(payload["id"]):
            return HttpResponseGone("This short link has reached its click limit.")
        skip_increment = True

    if request.method != "HEAD" and not is_bot_user_agent(ua):
        try:
            record_click_task.delay(
                payload["id"],
                ua,
                client_ip(request) or "",
                request.META.get("HTTP_REFERER", ""),
                skip_increment,
            )
        except Exception:  # noqa: BLE001
            logger.warning("Failed to enqueue click event for %s", short_code)

    response = HttpResponseRedirect(destination)
    response.status_code = payload["redirect_status"]
    return response
