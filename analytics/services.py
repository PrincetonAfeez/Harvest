"""Rollup + dimension-parsing services for short-link click analytics."""

from collections import Counter
from urllib.parse import urlsplit

from django.db import transaction
from django.utils import timezone

from shortlinks.models import ClickEvent

from .models import ClickRollup

# Simulated geo bucket set. Deterministic mapping of ip_hash -> country code.
_GEO_COUNTRIES = ["US", "GB", "DE", "FR", "CA", "IN", "BR", "JP", "AU", "NL"]


def parse_device(ua: str) -> tuple[str, str]:
    """Classify a user-agent into ``(device, browser)`` via simple substring heuristics."""
    ua = ua or ""
    low = ua.lower()

    if any(fragment in low for fragment in ("bot", "crawler", "spider")):
        return ("bot", "")

    if "ipad" in low or "tablet" in low:
        device = "tablet"
    elif "mobile" in low or "iphone" in low or "android" in low:
        device = "mobile"
    else:
        device = "desktop"

    # Order matters: Edge UAs contain "Chrome"/"Safari"; Chrome UAs contain "Safari".
    if "edg" in low:
        browser = "Edge"
    elif "chrome" in low:
        browser = "Chrome"
    elif "firefox" in low:
        browser = "Firefox"
    elif "safari" in low:
        browser = "Safari"
    else:
        browser = "other"

    return (device, browser)


GEO_IS_STUB = True  # Analytics by_country is simulated until a real GeoIP provider is wired.


def geo_lookup(ip_hash: str) -> str:
    """Return a simulated 2-letter country code derived deterministically from ip_hash.

    Returns "" when the hash is empty. See the module docstring: this is a stub in
    place of a real GeoIP lookup, which is impossible from a hashed IP.
    """
    if not ip_hash:
        return ""
    try:
        bucket = int(ip_hash[:8], 16)
    except ValueError:
        return ""
    return _GEO_COUNTRIES[bucket % len(_GEO_COUNTRIES)]


def referrer_host(referrer: str) -> str:
    """Return the host portion of a referrer URL, or "" if absent/unparseable."""
    if not referrer:
        return ""
    return urlsplit(referrer).hostname or ""


@transaction.atomic
def rollup_for_day(organization, day) -> int:
    """Idempotently rebuild ClickRollup rows for one org + day.

    Deletes existing rollups for the org/day, then recomputes them from ClickEvent
    rows created on that day, grouping by (short_link, device, browser, country,
    referrer_host). Returns the number of rollup rows written. ``organization`` may
    be an Organization instance or its id.
    """
    organization_id = organization if isinstance(organization, int) else organization.pk

    ClickRollup.objects.filter(organization_id=organization_id, day=day).delete()

    events = ClickEvent.objects.filter(
        organization_id=organization_id, created_at__date=day
    ).values_list("short_link_id", "user_agent", "ip_hash", "referrer", "is_bot")

    buckets: Counter = Counter()
    for short_link_id, user_agent, ip_hash, referrer, is_bot in events:
        device, browser = parse_device(user_agent)
        if is_bot:
            device, browser = "bot", ""
        country = geo_lookup(ip_hash)
        host = referrer_host(referrer)
        buckets[(short_link_id, device, browser, country, host)] += 1

    rows = [
        ClickRollup(
            organization_id=organization_id,
            short_link_id=short_link_id,
            day=day,
            device=device,
            browser=browser,
            country=country,
            referrer_host=host,
            count=count,
        )
        for (short_link_id, device, browser, country, host), count in buckets.items()
    ]
    ClickRollup.objects.bulk_create(rows)
    return len(rows)


def rollup_clicks(since=None) -> int:
    """Roll up recent click events into daily aggregates.

    Recomputes rollups (idempotently) for every (organization, day) pair that has
    ClickEvent rows in the trailing window. Defaults to the last 2 days; pass
    ``since`` (a date) to widen the lower bound. Returns total rollup rows written.
    """
    today = timezone.localdate()
    lower = since or (today - timezone.timedelta(days=1))

    pairs = (
        ClickEvent.objects.filter(created_at__date__gte=lower)
        .values_list("organization_id", "created_at")
    )
    # Collapse to distinct (organization_id, day) pairs python-side.
    seen: set[tuple[int, object]] = set()
    for organization_id, created_at in pairs:
        seen.add((organization_id, timezone.localtime(created_at).date()))

    written = 0
    for organization_id, day in seen:
        written += rollup_for_day(organization_id, day)
    return written


def top_stats(organization, short_link=None, days=30) -> dict:
    """Aggregate ClickRollup rows into a summary dict for an organization.

    Returns ``{"total", "by_device", "by_country", "by_day"}``. Optionally scope to
    a single ``short_link`` and to the trailing ``days`` window.
    """
    since = timezone.localdate() - timezone.timedelta(days=days)
    qs = ClickRollup.objects.filter(organization=organization, day__gte=since)
    if short_link is not None:
        qs = qs.filter(short_link=short_link)

    total = 0
    by_device: Counter = Counter()
    by_country: Counter = Counter()
    by_day: Counter = Counter()
    for device, country, day, count in qs.values_list("device", "country", "day", "count"):
        total += count
        by_device[device] += count
        if country:
            by_country[country] += count
        by_day[day] += count

    return {
        "total": total,
        "by_device": dict(by_device),
        "by_country": dict(by_country),
        "by_country_is_stub": GEO_IS_STUB,
        "by_day": [{"day": day, "count": count} for day, count in sorted(by_day.items())],
    }
