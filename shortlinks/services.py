"""Domain services for shortlinks."""

import hashlib
import secrets
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import F
from django.utils import timezone

from organizations.models import DomainPolicy, TenantContext
from urls.models import URLAsset

from .models import AbuseReport, ClickEvent, ShortLink

RESERVED_CODES = {"admin", "api", "support", "ops", "static", "r", "report"}
# Host labels / brands commonly used in phishing kits. Not a substitute for Safe Browsing.
FLAGGED_HOST_FRAGMENTS = {
    "malware", "phishing", "evil", "login-verify", "account-secure", "secure-login",
    "verify-account", "wallet-connect", "crypto-airdrop", "free-nitro", "steamcommunlty",
    "paypa1", "app1e-id", "micros0ft",
}
# Exact registered domains that are always blocked at creation/redirect time.
FLAGGED_HOSTS = {
    "bit.ly", "tinyurl.com", "t.co",  # nested shorteners amplify abuse
}
BOT_FRAGMENTS = {"bot", "crawler", "spider", "slackbot", "discordbot", "preview", "scanner", "facebookexternalhit"}
CACHE_TTL = 3600


def screen_destination(destination_url: str, organization=None) -> str:
    parts = urlsplit(destination_url)
    scheme = (parts.scheme or "").lower()
    if scheme not in {"http", "https"}:
        return "flagged"
    hostname = (parts.hostname or "").lower()
    if not hostname:
        return "flagged"
    if hostname in FLAGGED_HOSTS:
        return "flagged"
    if any(fragment in hostname for fragment in FLAGGED_HOST_FRAGMENTS):
        return "flagged"
    public_host = urlsplit(settings.HARVEST_PUBLIC_BASE_URL).hostname
    if public_host and hostname == public_host:
        return "flagged"
    if organization is not None:
        blocked = DomainPolicy.objects.filter(
            organization=organization, is_blocked=True
        ).values_list("domain", flat=True)
        for domain in blocked:
            domain = domain.lower().lstrip(".")
            if hostname == domain or hostname.endswith(f".{domain}"):
                return "flagged"
    return "clean"


def generate_code(length: int = 7) -> str:
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def create_short_link(ctx: TenantContext, url_asset: URLAsset, custom_alias: str = "", redirect_status: int = 302) -> ShortLink:
    if redirect_status not in {301, 302, 307, 308}:
        raise ValidationError("Unsupported redirect status.")
    code = custom_alias or generate_code()
    if code in RESERVED_CODES:
        raise ValidationError("This short code is reserved.")
    screening_status = screen_destination(url_asset.normalized_url, ctx.organization)
    for _attempt in range(8):
        try:
            link = ShortLink.objects.create(
                organization=ctx.organization,
                workspace=url_asset.workspace,
                url_asset=url_asset,
                short_code=code,
                custom_alias=custom_alias,
                destination_url_snapshot=url_asset.normalized_url,
                redirect_status=redirect_status,
                require_interstitial=screening_status == "flagged",
                screening_status=screening_status,
                created_by=ctx.actor if getattr(ctx.actor, "is_authenticated", False) else None,
            )
            cache.set(cache_key(code), _payload(link), timeout=CACHE_TTL)
            return link
        except IntegrityError as exc:
            if custom_alias:
                raise ValidationError("This custom alias is already in use.") from exc
            code = generate_code()
    raise ValidationError("Could not allocate a unique short code.")


def cache_key(short_code: str) -> str:
    return f"shortlink:{short_code}"


def _payload(link: ShortLink) -> dict:
    return {
        "id": link.id,
        "organization_id": link.organization_id,
        "destination": link.destination_url_snapshot,
        "redirect_status": link.redirect_status,
        "status": link.status,
        "expires_at": link.expires_at.isoformat() if link.expires_at else None,
        "require_interstitial": link.require_interstitial,
        "max_clicks": link.max_clicks,
        "click_count": link.click_count,
        "has_variants": link.has_variants,
    }


def build_utm(url: str, source="", medium="", campaign="", term="", content="") -> str:
    """Compose a destination URL with UTM campaign parameters."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    for key, value in {
        "utm_source": source, "utm_medium": medium, "utm_campaign": campaign,
        "utm_term": term, "utm_content": content,
    }.items():
        if value:
            params[key] = value
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


def qr_svg(data: str) -> str | None:
    """Return an SVG QR code for `data`, or None if the qr library is unavailable."""
    try:
        import segno
    except Exception:  # pragma: no cover - optional dependency
        return None
    import io

    buf = io.BytesIO()
    segno.make(data, error="m").save(buf, kind="svg", scale=4)
    return buf.getvalue().decode("utf-8")


def pick_destination(link: ShortLink, device: str = "desktop", country: str = "") -> str:
    """Choose a variant destination by device/country targeting, then weighted A/B.

    Re-screens the chosen destination at redirect time so a previously-clean URL
    that later fails policy falls back to the asset snapshot (or interstitial).
    """
    import random

    variants = list(link.variants.filter(is_active=True))
    if not variants:
        return link.destination_url_snapshot
    matches = [
        v for v in variants
        if v.target_device in ("any", device) and (not v.target_country or v.target_country == country)
    ] or variants
    chosen = random.choices(matches, weights=[max(1, v.weight) for v in matches], k=1)[0]
    destination = chosen.destination_url
    if screen_destination(destination, link.organization) == "flagged":
        return link.destination_url_snapshot
    return destination


def resolve_short_link(short_code: str) -> dict | None:
    """O(1) cache-first resolution; returns a lightweight payload dict."""
    payload = cache.get(cache_key(short_code))
    if payload is not None:
        return payload
    link = (
        ShortLink.objects.select_related("organization")
        .filter(short_code=short_code)
        .first()
    )
    if not link:
        return None
    payload = _payload(link)
    cache.set(cache_key(short_code), payload, timeout=CACHE_TTL)
    return payload


def invalidate_cache(short_code: str) -> None:
    cache.delete(cache_key(short_code))


def payload_is_expired(payload: dict) -> bool:
    expires_at = payload.get("expires_at")
    if not expires_at:
        return False
    parsed = timezone.datetime.fromisoformat(expires_at)
    return parsed <= timezone.now()


def payload_click_limit_reached(payload: dict) -> bool:
    """Prefer a live DB read when a click cap is configured (cache can be stale)."""
    max_clicks = payload.get("max_clicks")
    if not max_clicks:
        return False
    live = (
        ShortLink.objects.filter(id=payload["id"])
        .values_list("click_count", "status")
        .first()
    )
    if live is None:
        return True
    click_count, status = live
    if status != ShortLink.Status.ACTIVE:
        return True
    return click_count >= max_clicks


def claim_click_slot(link_id: int) -> bool:
    """Atomically reserve one click against max_clicks. Returns False if capped/inactive."""
    from django.db import transaction

    with transaction.atomic():
        link = ShortLink.objects.select_for_update().filter(id=link_id).first()
        if link is None or link.status != ShortLink.Status.ACTIVE:
            return False
        if link.max_clicks and link.click_count >= link.max_clicks:
            if link.status == ShortLink.Status.ACTIVE:
                link.status = ShortLink.Status.EXPIRED
                link.save(update_fields=["status", "updated_at"])
                invalidate_cache(link.short_code)
            return False
        ShortLink.objects.filter(id=link_id).update(click_count=F("click_count") + 1)
        link.refresh_from_db(fields=["click_count", "max_clicks", "status", "short_code"])
        if link.max_clicks and link.click_count >= link.max_clicks:
            link.status = ShortLink.Status.EXPIRED
            link.save(update_fields=["status", "updated_at"])
        invalidate_cache(link.short_code)
        return True


def is_bot_user_agent(ua: str) -> bool:
    return any(fragment in ua.lower() for fragment in BOT_FRAGMENTS)


def record_click(link_id: int, user_agent: str, ip: str, referrer: str, skip_increment: bool = False) -> None:
    """Persist a click and enforce max_clicks. Runs off the redirect hot path."""
    link = ShortLink.objects.filter(id=link_id).first()
    if not link:
        return
    is_bot = is_bot_user_agent(user_agent)
    ClickEvent.objects.create(
        short_link=link,
        organization=link.organization,
        user_agent=user_agent,
        ip_hash=hashlib.sha256(ip.encode("utf-8")).hexdigest() if ip else "",
        referrer=referrer,
        is_bot=is_bot,
    )
    if is_bot or skip_increment:
        return  # bots excluded; skip_increment when claim_click_slot already counted
    from django.db import transaction

    with transaction.atomic():
        link = ShortLink.objects.select_for_update().filter(id=link_id).first()
        if link is None:
            return
        ShortLink.objects.filter(id=link_id).update(click_count=F("click_count") + 1)
        link.refresh_from_db(fields=["click_count", "status", "max_clicks", "short_code"])
        if link.max_clicks and link.click_count >= link.max_clicks and link.status == ShortLink.Status.ACTIVE:
            link.status = ShortLink.Status.EXPIRED
            link.save(update_fields=["status", "updated_at"])
        invalidate_cache(link.short_code)


def report_abuse(short_code: str, reason: str, reporter_email: str = "") -> AbuseReport | None:
    link = ShortLink.objects.filter(short_code=short_code).first()
    if not link:
        return None
    return AbuseReport.objects.create(short_link=link, reason=reason or "unspecified", reporter_email=reporter_email)


def takedown_link(link: ShortLink) -> None:
    link.status = ShortLink.Status.DISABLED
    link.save(update_fields=["status", "updated_at"])
    invalidate_cache(link.short_code)
