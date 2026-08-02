"""Domain services for feeds."""

import hashlib

from django.db import transaction
from django.db.models import Min
from django.utils import timezone

from audit.services import emit_event
from harvest.safexml import safe_fromstring

from .models import FeedItem, FeedSubscription


def reap_stuck_feeds(max_seconds: int = 1800) -> int:
    """Clear in-flight markers left by crashed workers so the feed can poll again."""
    cutoff = timezone.now() - timezone.timedelta(seconds=max_seconds)
    return FeedSubscription.objects.filter(in_progress=True, in_progress_since__lte=cutoff).update(
        in_progress=False, in_progress_since=None
    )


def claim_due_feeds(limit: int = 100) -> list[int]:
    now = timezone.now()
    claimed: list[int] = []
    with transaction.atomic():
        subs = (
            FeedSubscription.objects.select_for_update(skip_locked=True)
            .filter(status=FeedSubscription.Status.ACTIVE, is_active=True, next_poll_at__lte=now, in_progress=False)
            .order_by("organization_id", "next_poll_at")[:limit]
        )
        for sub in subs:
            sub.in_progress = True
            sub.in_progress_since = now
            sub.save(update_fields=["in_progress", "in_progress_since", "updated_at"])
            claimed.append(sub.id)
    return claimed


def parse_feed_items(xml_text: str) -> list[dict[str, str]]:
    root = safe_fromstring(xml_text)
    items = []
    for item in root.findall(".//item") + root.findall(".//{http://www.w3.org/2005/Atom}entry"):
        title = item.findtext("title") or item.findtext("{http://www.w3.org/2005/Atom}title") or ""
        link = item.findtext("link") or ""
        atom_link = item.find("{http://www.w3.org/2005/Atom}link")
        if atom_link is not None:
            link = atom_link.attrib.get("href", link)
        guid = (
            item.findtext("guid")
            or item.findtext("{http://www.w3.org/2005/Atom}id")
            or item.findtext("id")
            or link
            or title
        )
        summary = item.findtext("description") or item.findtext("{http://www.w3.org/2005/Atom}summary") or ""
        author = item.findtext("author") or item.findtext("{http://www.w3.org/2005/Atom}author/{http://www.w3.org/2005/Atom}name") or ""
        summary_hash = hashlib.sha256(summary.encode()).hexdigest()
        content_hash = hashlib.sha256(f"{title}\n{link}\n{summary}".encode()).hexdigest()
        items.append(
            {
                "guid": guid,
                "url": link,
                "title": title,
                "author": author,
                "summary_hash": summary_hash,
                "content_hash": content_hash,
            }
        )
    return items


def upsert_feed_items(subscription: FeedSubscription, xml_text: str) -> tuple[int, int]:
    created = changed = 0
    seen = set()
    for item in parse_feed_items(xml_text):
        seen.add(item["guid"])
        instance, was_created = FeedItem.objects.get_or_create(
            subscription=subscription,
            guid=item["guid"],
            defaults={"organization": subscription.organization, **item},
        )
        if was_created:
            created += 1
            emit_event(subscription.organization, "FeedItemDiscovered", "FeedSubscription", subscription.id,
                       {"guid": item["guid"], "url": item["url"]}, subscription.workspace)
        else:
            updates = ["last_seen_at"]
            # An item present again is neither removed nor aged out, regardless of content change.
            if instance.aged_out or instance.removed:
                instance.aged_out = False
                instance.removed = False
                updates += ["aged_out", "removed"]
            if instance.content_hash != item["content_hash"]:
                instance.title = item["title"]
                instance.url = item["url"]
                instance.author = item["author"]
                instance.summary_hash = item["summary_hash"]
                instance.content_hash = item["content_hash"]
                updates += ["title", "url", "author", "summary_hash", "content_hash"]
                changed += 1
            instance.save(update_fields=[*updates, "updated_at"])

    _reconcile_absent_items(subscription, seen)
    return created, changed


def _reconcile_absent_items(subscription: FeedSubscription, seen: set) -> None:
    """Distinguish genuine removals from normal aged-out window churn (spec §12)."""
    present = FeedItem.objects.filter(subscription=subscription, guid__in=seen)
    oldest_present = present.aggregate(oldest=Min("first_seen_at"))["oldest"]
    absent = FeedItem.objects.filter(subscription=subscription).exclude(guid__in=seen).filter(removed=False)
    for item in absent:
        # A newer item vanished while an older sibling still survives -> genuine removal.
        if oldest_present is not None and item.first_seen_at > oldest_present:
            item.removed = True
            item.save(update_fields=["removed", "updated_at"])
            emit_event(subscription.organization, "FeedItemRemoved", "FeedSubscription", subscription.id,
                       {"guid": item.guid}, subscription.workspace)
        elif not item.aged_out:
            item.aged_out = True
            item.save(update_fields=["aged_out", "updated_at"])


def mark_polled(subscription: FeedSubscription, success: bool) -> None:
    now = timezone.now()
    subscription.last_polled_at = now
    subscription.next_poll_at = now + timezone.timedelta(seconds=subscription.poll_interval_seconds)
    if success:
        subscription.last_success_at = now
        subscription.failure_count = 0
        subscription.status = FeedSubscription.Status.ACTIVE
    else:
        subscription.failure_count += 1
        if subscription.failure_count >= 5:
            subscription.status = FeedSubscription.Status.FAILED
    subscription.in_progress = False
    subscription.in_progress_since = None
    subscription.save(
        update_fields=[
            "last_polled_at", "next_poll_at", "last_success_at", "failure_count",
            "status", "in_progress", "in_progress_since", "updated_at",
        ]
    )
