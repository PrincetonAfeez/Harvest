"""Domain services for sitemaps."""

import hashlib

from django.db import transaction
from django.utils import timezone

from audit.services import emit_event
from harvest.safexml import safe_fromstring

from .models import SitemapSubscription, SitemapURLSnapshot

MAX_INDEX_CHILDREN = 50


def parse_sitemap(xml_text: str) -> dict[str, list]:
    """Return {"urls": [...], "sitemaps": [child sitemap urls]} handling sitemap indexes."""
    root = safe_fromstring(xml_text)
    urls = []
    for node in root.findall(".//{*}url"):
        url = node.findtext("{*}loc") or ""
        lastmod = node.findtext("{*}lastmod") or ""
        if url:
            content_hash = hashlib.sha256(f"{url}\n{lastmod}".encode()).hexdigest()
            urls.append({"url": url, "lastmod": lastmod, "content_hash": content_hash})
    child_sitemaps = []
    for node in root.findall(".//{*}sitemap"):
        loc = node.findtext("{*}loc") or ""
        if loc:
            child_sitemaps.append(loc)
    return {"urls": urls, "sitemaps": child_sitemaps[:MAX_INDEX_CHILDREN]}


def parse_sitemap_urls(xml_text: str) -> list[dict[str, str]]:
    return parse_sitemap(xml_text)["urls"]


def upsert_sitemap_urls(subscription: SitemapSubscription, url_items: list[dict[str, str]]) -> tuple[int, int]:
    created = changed = 0
    seen = set()
    for item in url_items:
        seen.add(item["url"])
        instance, was_created = SitemapURLSnapshot.objects.get_or_create(
            subscription=subscription,
            url=item["url"],
            defaults={"organization": subscription.organization, **item},
        )
        if was_created:
            created += 1
            emit_event(subscription.organization, "SitemapURLDiscovered", "SitemapSubscription", subscription.id,
                       {"url": item["url"]}, subscription.workspace)
        else:
            updates = ["last_seen_at"]
            if instance.removed:  # present again -> no longer removed
                instance.removed = False
                updates.append("removed")
            if instance.content_hash != item["content_hash"]:
                instance.lastmod = item["lastmod"]
                instance.content_hash = item["content_hash"]
                updates += ["lastmod", "content_hash"]
                changed += 1
            instance.save(update_fields=[*updates, "updated_at"])
    if seen:
        SitemapURLSnapshot.objects.filter(subscription=subscription).exclude(url__in=seen).filter(removed=False).update(removed=True)
    return created, changed


def reap_stuck_sitemaps(max_seconds: int = 1800) -> int:
    """Clear in-flight markers left by crashed workers so the sitemap can poll again."""
    cutoff = timezone.now() - timezone.timedelta(seconds=max_seconds)
    return SitemapSubscription.objects.filter(in_progress=True, in_progress_since__lte=cutoff).update(
        in_progress=False, in_progress_since=None
    )


def claim_due_sitemaps(limit: int = 100) -> list[int]:
    now = timezone.now()
    claimed: list[int] = []
    with transaction.atomic():
        subs = (
            SitemapSubscription.objects.select_for_update(skip_locked=True)
            .filter(status=SitemapSubscription.Status.ACTIVE, is_active=True, next_poll_at__lte=now, in_progress=False)
            .order_by("organization_id", "next_poll_at")[:limit]
        )
        for sub in subs:
            sub.in_progress = True
            sub.in_progress_since = now
            sub.save(update_fields=["in_progress", "in_progress_since", "updated_at"])
            claimed.append(sub.id)
    return claimed


def mark_polled(subscription: SitemapSubscription, success: bool) -> None:
    now = timezone.now()
    subscription.last_polled_at = now
    subscription.next_poll_at = now + timezone.timedelta(seconds=subscription.poll_interval_seconds)
    if success:
        subscription.last_success_at = now
        subscription.failure_count = 0
        subscription.status = SitemapSubscription.Status.ACTIVE
    else:
        subscription.failure_count += 1
        if subscription.failure_count >= 5:
            subscription.status = SitemapSubscription.Status.FAILED
    subscription.in_progress = False
    subscription.in_progress_since = None
    subscription.save(
        update_fields=[
            "last_polled_at", "next_poll_at", "last_success_at", "failure_count",
            "status", "in_progress", "in_progress_since", "updated_at",
        ]
    )
