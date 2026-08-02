"""Feed and sitemap claim/reap/parse/upsert services."""
import pytest
from django.utils import timezone

from feeds.models import FeedItem, FeedSubscription
from feeds.services import (
    claim_due_feeds,
    mark_polled,
    parse_feed_items,
    reap_stuck_feeds,
    upsert_feed_items,
)
from organizations.models import TenantContext
from sitemaps.models import SitemapSubscription, SitemapURLSnapshot
from sitemaps.services import (
    claim_due_sitemaps,
    mark_polled as mark_sitemap_polled,
    parse_sitemap,
    parse_sitemap_urls,
    reap_stuck_sitemaps,
    upsert_sitemap_urls,
)
from urls.services import get_or_create_url_asset

RSS = """<?xml version="1.0"?>
<rss version="2.0"><channel>
  <title>Demo</title>
  <item>
    <title>First</title>
    <link>https://feed.example/1</link>
    <guid>guid-1</guid>
    <description>Hello</description>
    <author>alice</author>
  </item>
  <item>
    <title>Second</title>
    <link>https://feed.example/2</link>
    <guid>guid-2</guid>
    <description>World</description>
  </item>
</channel></rss>
"""

ATOM = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom</title>
  <entry>
    <title>A1</title>
    <id>atom-1</id>
    <link href="https://atom.example/1"/>
    <summary>sum</summary>
    <author><name>bob</name></author>
  </entry>
</feed>
"""

SITEMAP = """<?xml version="1.0"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://site.example/a</loc><lastmod>2024-01-01</lastmod></url>
  <url><loc>https://site.example/b</loc><lastmod>2024-02-01</lastmod></url>
</urlset>
"""

SITEMAP_INDEX = """<?xml version="1.0"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://site.example/sm1.xml</loc></sitemap>
  <sitemap><loc>https://site.example/sm2.xml</loc></sitemap>
</sitemapindex>
"""


def _feed_sub(tenant, url="https://feed.example/rss.xml", **kwargs):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), url)
    defaults = {
        "organization": org,
        "workspace": ws,
        "url_asset": asset,
        "next_poll_at": timezone.now() - timezone.timedelta(minutes=1),
        "status": FeedSubscription.Status.ACTIVE,
        "is_active": True,
    }
    defaults.update(kwargs)
    return FeedSubscription.objects.create(**defaults)


def _sitemap_sub(tenant, url="https://site.example/sitemap.xml", **kwargs):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), url)
    defaults = {
        "organization": org,
        "workspace": ws,
        "url_asset": asset,
        "next_poll_at": timezone.now() - timezone.timedelta(minutes=1),
        "status": SitemapSubscription.Status.ACTIVE,
        "is_active": True,
    }
    defaults.update(kwargs)
    return SitemapSubscription.objects.create(**defaults)


# ---------- feeds: claim / reap ----------


@pytest.mark.django_db
def test_claim_due_feeds_marks_in_progress(tenant):
    sub = _feed_sub(tenant)
    claimed = claim_due_feeds()
    assert sub.id in claimed
    sub.refresh_from_db()
    assert sub.in_progress is True
    assert sub.in_progress_since is not None


@pytest.mark.django_db
def test_claim_due_feeds_skips_in_progress(tenant):
    sub = _feed_sub(tenant, in_progress=True, in_progress_since=timezone.now())
    assert claim_due_feeds() == []
    sub.refresh_from_db()
    assert sub.in_progress is True


@pytest.mark.django_db
def test_claim_due_feeds_skips_paused(tenant):
    _feed_sub(tenant, status=FeedSubscription.Status.PAUSED)
    assert claim_due_feeds() == []


@pytest.mark.django_db
def test_claim_due_feeds_skips_inactive(tenant):
    _feed_sub(tenant, is_active=False)
    assert claim_due_feeds() == []


@pytest.mark.django_db
def test_claim_due_feeds_skips_future(tenant):
    _feed_sub(tenant, next_poll_at=timezone.now() + timezone.timedelta(hours=1))
    assert claim_due_feeds() == []


@pytest.mark.django_db
def test_claim_due_feeds_respects_limit(tenant):
    for i in range(3):
        _feed_sub(tenant, url=f"https://feed.example/rss-{i}.xml")
    claimed = claim_due_feeds(limit=2)
    assert len(claimed) == 2


@pytest.mark.django_db
def test_reap_stuck_feeds_clears_old(tenant):
    sub = _feed_sub(
        tenant,
        in_progress=True,
        in_progress_since=timezone.now() - timezone.timedelta(hours=2),
    )
    n = reap_stuck_feeds(max_seconds=1800)
    assert n == 1
    sub.refresh_from_db()
    assert sub.in_progress is False
    assert sub.in_progress_since is None


@pytest.mark.django_db
def test_reap_stuck_feeds_leaves_fresh(tenant):
    sub = _feed_sub(
        tenant,
        in_progress=True,
        in_progress_since=timezone.now() - timezone.timedelta(seconds=10),
    )
    assert reap_stuck_feeds(max_seconds=1800) == 0
    sub.refresh_from_db()
    assert sub.in_progress is True


# ---------- feeds: parse / upsert ----------


def test_parse_feed_items_rss():
    items = parse_feed_items(RSS)
    assert len(items) == 2
    assert items[0]["guid"] == "guid-1"
    assert items[0]["url"] == "https://feed.example/1"
    assert items[0]["title"] == "First"
    assert items[0]["author"] == "alice"
    assert items[0]["content_hash"]


def test_parse_feed_items_atom():
    items = parse_feed_items(ATOM)
    assert len(items) == 1
    assert items[0]["guid"] == "atom-1"
    assert items[0]["url"] == "https://atom.example/1"
    assert items[0]["author"] == "bob"


@pytest.mark.django_db
def test_upsert_feed_items_creates(tenant):
    sub = _feed_sub(tenant)
    created, changed = upsert_feed_items(sub, RSS)
    assert created == 2
    assert changed == 0
    assert FeedItem.objects.filter(subscription=sub).count() == 2


@pytest.mark.django_db
def test_upsert_feed_items_detects_change(tenant):
    sub = _feed_sub(tenant)
    upsert_feed_items(sub, RSS)
    updated = RSS.replace("Hello", "Hello again")
    created, changed = upsert_feed_items(sub, updated)
    assert created == 0
    assert changed == 1


@pytest.mark.django_db
def test_upsert_feed_items_marks_removed(tenant):
    sub = _feed_sub(tenant)
    upsert_feed_items(sub, RSS)
    # Drop guid-2; keep guid-1 — guid-2 is newer than oldest present → removed.
    slim = """<?xml version="1.0"?><rss version="2.0"><channel>
      <item><title>First</title><link>https://feed.example/1</link><guid>guid-1</guid><description>Hello</description></item>
    </channel></rss>"""
    upsert_feed_items(sub, slim)
    gone = FeedItem.objects.get(subscription=sub, guid="guid-2")
    assert gone.removed or gone.aged_out


@pytest.mark.django_db
def test_upsert_resurrects_aged_out(tenant):
    sub = _feed_sub(tenant)
    upsert_feed_items(sub, RSS)
    item = FeedItem.objects.get(subscription=sub, guid="guid-1")
    item.aged_out = True
    item.save(update_fields=["aged_out"])
    upsert_feed_items(sub, RSS)
    item.refresh_from_db()
    assert item.aged_out is False


@pytest.mark.django_db
def test_mark_polled_success_and_failure(tenant):
    sub = _feed_sub(tenant, in_progress=True, in_progress_since=timezone.now())
    mark_polled(sub, success=True)
    sub.refresh_from_db()
    assert sub.failure_count == 0
    assert sub.in_progress is False
    assert sub.status == FeedSubscription.Status.ACTIVE

    for _ in range(5):
        mark_polled(sub, success=False)
    sub.refresh_from_db()
    assert sub.status == FeedSubscription.Status.FAILED
    assert sub.failure_count >= 5


# ---------- sitemaps: claim / reap ----------


@pytest.mark.django_db
def test_claim_due_sitemaps_marks_in_progress(tenant):
    sub = _sitemap_sub(tenant)
    claimed = claim_due_sitemaps()
    assert sub.id in claimed
    sub.refresh_from_db()
    assert sub.in_progress is True


@pytest.mark.django_db
def test_claim_due_sitemaps_skips_in_progress(tenant):
    _sitemap_sub(tenant, in_progress=True, in_progress_since=timezone.now())
    assert claim_due_sitemaps() == []


@pytest.mark.django_db
def test_claim_due_sitemaps_skips_inactive(tenant):
    _sitemap_sub(tenant, is_active=False)
    assert claim_due_sitemaps() == []


@pytest.mark.django_db
def test_reap_stuck_sitemaps_clears_old(tenant):
    sub = _sitemap_sub(
        tenant,
        in_progress=True,
        in_progress_since=timezone.now() - timezone.timedelta(hours=3),
    )
    assert reap_stuck_sitemaps(max_seconds=1800) == 1
    sub.refresh_from_db()
    assert sub.in_progress is False


@pytest.mark.django_db
def test_reap_stuck_sitemaps_leaves_fresh(tenant):
    sub = _sitemap_sub(
        tenant,
        in_progress=True,
        in_progress_since=timezone.now() - timezone.timedelta(seconds=5),
    )
    assert reap_stuck_sitemaps(max_seconds=1800) == 0
    sub.refresh_from_db()
    assert sub.in_progress is True


# ---------- sitemaps: parse / upsert ----------


def test_parse_sitemap_urls():
    parsed = parse_sitemap(SITEMAP)
    assert len(parsed["urls"]) == 2
    assert parsed["urls"][0]["url"] == "https://site.example/a"
    assert parsed["urls"][0]["lastmod"] == "2024-01-01"
    assert parsed["sitemaps"] == []
    assert len(parse_sitemap_urls(SITEMAP)) == 2


def test_parse_sitemap_index():
    parsed = parse_sitemap(SITEMAP_INDEX)
    assert parsed["urls"] == []
    assert parsed["sitemaps"] == [
        "https://site.example/sm1.xml",
        "https://site.example/sm2.xml",
    ]


@pytest.mark.django_db
def test_upsert_sitemap_urls_creates_and_changes(tenant):
    sub = _sitemap_sub(tenant)
    items = parse_sitemap_urls(SITEMAP)
    created, changed = upsert_sitemap_urls(sub, items)
    assert created == 2
    assert changed == 0
    items[0]["lastmod"] = "2025-01-01"
    items[0]["content_hash"] = "changed" + "0" * 57
    created, changed = upsert_sitemap_urls(sub, items)
    assert created == 0
    assert changed == 1


@pytest.mark.django_db
def test_upsert_sitemap_marks_absent_removed(tenant):
    sub = _sitemap_sub(tenant)
    items = parse_sitemap_urls(SITEMAP)
    upsert_sitemap_urls(sub, items)
    upsert_sitemap_urls(sub, [items[0]])
    gone = SitemapURLSnapshot.objects.get(subscription=sub, url="https://site.example/b")
    assert gone.removed is True


@pytest.mark.django_db
def test_upsert_sitemap_unremoves_when_present_again(tenant):
    sub = _sitemap_sub(tenant)
    items = parse_sitemap_urls(SITEMAP)
    upsert_sitemap_urls(sub, items)
    upsert_sitemap_urls(sub, [items[0]])
    upsert_sitemap_urls(sub, items)
    b = SitemapURLSnapshot.objects.get(subscription=sub, url="https://site.example/b")
    assert b.removed is False


@pytest.mark.django_db
def test_mark_sitemap_polled(tenant):
    sub = _sitemap_sub(tenant, in_progress=True, in_progress_since=timezone.now())
    mark_sitemap_polled(sub, success=True)
    sub.refresh_from_db()
    assert sub.in_progress is False
    assert sub.failure_count == 0
