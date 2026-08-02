"""Celery tasks for feeds."""

from celery import shared_task

from fetching.fetcher import FetchPolicy
from fetching.services import fetch_url_asset
from organizations.models import TenantContext

from .models import FeedSubscription
from .services import claim_due_feeds, mark_polled, reap_stuck_feeds, upsert_feed_items


@shared_task
def dispatch_due_feed_polls() -> int:
    claimed = claim_due_feeds()
    for subscription_id in claimed:
        poll_feed.delay(subscription_id)
    return len(claimed)


@shared_task(name="feeds.tasks.reap_stuck_feeds")
def reap_stuck_feeds_task() -> int:
    return reap_stuck_feeds()


@shared_task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 2})
def poll_feed(self, subscription_id: int) -> None:
    subscription = FeedSubscription.objects.select_related("organization", "workspace", "url_asset").get(id=subscription_id)
    ctx = TenantContext(subscription.organization, subscription.workspace)
    try:
        snapshot = fetch_url_asset(ctx, subscription.url_asset, FetchPolicy(read_timeout=10.0, total_timeout=20.0))
        if snapshot.failure_category:
            mark_polled(subscription, success=False)
            return
        body = getattr(snapshot, "fetched_body", b"")
        body = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
        upsert_feed_items(subscription, body)
        mark_polled(subscription, success=True)
    except Exception:
        mark_polled(subscription, success=False)
        raise
