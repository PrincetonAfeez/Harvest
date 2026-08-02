"""Celery tasks for sitemaps."""

from celery import shared_task

from fetching.fetcher import Fetcher, FetchNetworkError, FetchPolicy, FetchPolicyError
from fetching.services import fetch_url_asset
from organizations.models import TenantContext

from .models import SitemapSubscription
from .services import claim_due_sitemaps, mark_polled, parse_sitemap, reap_stuck_sitemaps, upsert_sitemap_urls


@shared_task
def dispatch_due_sitemap_polls() -> int:
    claimed = claim_due_sitemaps()
    for subscription_id in claimed:
        poll_sitemap.delay(subscription_id)
    return len(claimed)


@shared_task(name="sitemaps.tasks.reap_stuck_sitemaps")
def reap_stuck_sitemaps_task() -> int:
    return reap_stuck_sitemaps()


def _fetch_text(url: str) -> str:
    result = Fetcher().fetch(url, FetchPolicy(read_timeout=20.0, total_timeout=40.0))
    return result.body.decode("utf-8", errors="replace")


@shared_task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 2})
def poll_sitemap(self, subscription_id: int) -> None:
    subscription = SitemapSubscription.objects.select_related("organization", "workspace", "url_asset").get(id=subscription_id)
    ctx = TenantContext(subscription.organization, subscription.workspace)
    try:
        snapshot = fetch_url_asset(ctx, subscription.url_asset, FetchPolicy(read_timeout=20.0, total_timeout=40.0))
        if snapshot.failure_category:
            mark_polled(subscription, success=False)
            return
        body = getattr(snapshot, "fetched_body", b"")
        body = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
        parsed = parse_sitemap(body)
        all_urls = list(parsed["urls"])
        # Expand a sitemap index one level (bounded) through the SSRF-safe fetcher.
        for child_url in parsed["sitemaps"]:
            try:
                child_parsed = parse_sitemap(_fetch_text(child_url))
                all_urls.extend(child_parsed["urls"])
            except (FetchPolicyError, FetchNetworkError, ValueError):
                continue
        upsert_sitemap_urls(subscription, all_urls)
        mark_polled(subscription, success=True)
    except Exception:
        mark_polled(subscription, success=False)
        raise
