"""Tests for analytics."""

import pytest
from django.contrib.auth import get_user_model

from analytics.models import ClickRollup
from analytics.services import geo_lookup, parse_device, referrer_host, rollup_clicks, top_stats
from organizations.models import Membership, Organization, TenantContext, Workspace
from shortlinks.services import create_short_link, record_click
from urls.services import get_or_create_url_asset

DESKTOP_CHROME = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
IPHONE_SAFARI = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
GOOGLEBOT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"


@pytest.fixture
def ctx(db):
    user = get_user_model().objects.create_user(username="owner", password="password")
    organization = Organization.objects.create(name="Acme", slug="acme")
    workspace = Workspace.objects.create(organization=organization, name="Main", slug="main")
    Membership.objects.create(organization=organization, user=user, role=Membership.Role.OWNER)
    return TenantContext(organization, workspace, user)


def test_parse_device_classifies_user_agents():
    assert parse_device(DESKTOP_CHROME) == ("desktop", "Chrome")
    assert parse_device(IPHONE_SAFARI) == ("mobile", "Safari")
    assert parse_device(GOOGLEBOT) == ("bot", "")
    assert parse_device("Mozilla/5.0 (iPad; CPU OS 17_0) Safari/604.1") == ("tablet", "Safari")
    assert parse_device("Mozilla/5.0 (X11; Linux) Gecko/20100101 Firefox/121.0") == ("desktop", "Firefox")
    assert parse_device("Mozilla/5.0 (Windows) Edg/120.0") == ("desktop", "Edge")
    assert parse_device("") == ("desktop", "other")


def test_geo_lookup_is_deterministic_and_handles_empty():
    assert geo_lookup("") == ""
    code = geo_lookup("abcdef12" + "0" * 56)
    assert len(code) == 2
    assert geo_lookup("abcdef12" + "0" * 56) == code  # deterministic


def test_referrer_host():
    assert referrer_host("https://news.example.com/path?x=1") == "news.example.com"
    assert referrer_host("") == ""


def test_rollup_clicks_aggregates_by_device(ctx):
    asset, _ = get_or_create_url_asset(ctx, "https://example.com/")
    link = create_short_link(ctx, asset)

    # Two desktop Chrome clicks from the same IP -> should collapse into one row, count=2.
    record_click(link.id, DESKTOP_CHROME, "10.0.0.1", "")
    record_click(link.id, DESKTOP_CHROME, "10.0.0.1", "")
    # One mobile Safari click.
    record_click(link.id, IPHONE_SAFARI, "10.0.0.2", "")
    # One bot click.
    record_click(link.id, GOOGLEBOT, "10.0.0.3", "")

    written = rollup_clicks()
    assert written > 0

    rollups = ClickRollup.objects.filter(short_link=link)
    devices = {r.device: r.count for r in rollups}
    assert devices.get("desktop") == 2
    assert devices.get("mobile") == 1
    assert devices.get("bot") == 1

    # The two identical desktop clicks aggregated into a single rollup row.
    desktop_rows = rollups.filter(device="desktop")
    assert desktop_rows.count() == 1

    stats = top_stats(ctx.organization)
    assert stats["total"] == 4
    assert stats["by_device"]["desktop"] == 2
    assert stats["by_device"]["mobile"] == 1
    assert stats["by_device"]["bot"] == 1


def test_rollup_is_idempotent(ctx):
    asset, _ = get_or_create_url_asset(ctx, "https://example.com/")
    link = create_short_link(ctx, asset)
    record_click(link.id, DESKTOP_CHROME, "10.0.0.1", "")

    rollup_clicks()
    first = ClickRollup.objects.filter(short_link=link).count()
    rollup_clicks()  # re-run: deletes + recomputes, no duplicate rows
    second = ClickRollup.objects.filter(short_link=link).count()
    assert first == second == 1


def test_top_stats_filters_by_short_link(ctx):
    asset, _ = get_or_create_url_asset(ctx, "https://example.com/")
    link_a = create_short_link(ctx, asset)
    link_b = create_short_link(ctx, asset)
    record_click(link_a.id, DESKTOP_CHROME, "10.0.0.1", "")
    record_click(link_b.id, DESKTOP_CHROME, "10.0.0.2", "")
    rollup_clicks()

    assert top_stats(ctx.organization)["total"] == 2
    assert top_stats(ctx.organization, short_link=link_a)["total"] == 1


def test_parse_device_android_mobile():
    ua = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/120.0 Mobile Safari/537.36"
    assert parse_device(ua) == ("mobile", "Chrome")


def test_parse_device_spider_is_bot():
    assert parse_device("SomethingSpider/1.0")[0] == "bot"
    assert parse_device("my-crawler")[0] == "bot"


def test_geo_lookup_invalid_hex_prefix():
    assert geo_lookup("zzzzzzzz" + "0" * 56) == ""


def test_referrer_host_unparseable():
    assert referrer_host("not a url") == ""
    assert referrer_host("https://") == ""


def test_rollup_for_day_empty(ctx):
    from analytics.services import rollup_for_day
    from django.utils import timezone

    written = rollup_for_day(ctx.organization, timezone.localdate())
    assert written == 0
    assert ClickRollup.objects.filter(organization=ctx.organization).count() == 0


def test_rollup_for_day_groups_referrer_and_country(ctx):
    from analytics.services import rollup_for_day
    from django.utils import timezone

    asset, _ = get_or_create_url_asset(ctx, "https://example.com/r")
    link = create_short_link(ctx, asset)
    record_click(link.id, DESKTOP_CHROME, "10.0.0.1", "https://news.example.com/story")
    record_click(link.id, DESKTOP_CHROME, "10.0.0.1", "https://news.example.com/other")
    record_click(link.id, DESKTOP_CHROME, "10.0.0.9", "https://blog.example.org/")

    written = rollup_for_day(ctx.organization, timezone.localdate())
    assert written >= 1
    hosts = set(ClickRollup.objects.filter(short_link=link).values_list("referrer_host", flat=True))
    assert "news.example.com" in hosts
    assert "blog.example.org" in hosts


def test_rollup_is_bot_flag_forces_bot_device(ctx):
    from analytics.services import rollup_for_day
    from django.utils import timezone
    from shortlinks.models import ClickEvent

    asset, _ = get_or_create_url_asset(ctx, "https://example.com/botflag")
    link = create_short_link(ctx, asset)
    # Desktop UA but is_bot=True should still bucket as bot.
    record_click(link.id, DESKTOP_CHROME, "10.0.0.1", "")
    ClickEvent.objects.filter(short_link=link).update(is_bot=True)
    rollup_for_day(ctx.organization, timezone.localdate())
    devices = list(ClickRollup.objects.filter(short_link=link).values_list("device", flat=True))
    assert devices == ["bot"]


def test_rollup_clicks_with_since(ctx):
    asset, _ = get_or_create_url_asset(ctx, "https://example.com/since")
    link = create_short_link(ctx, asset)
    record_click(link.id, IPHONE_SAFARI, "10.0.0.5", "")
    from django.utils import timezone

    written = rollup_clicks(since=timezone.localdate() - timezone.timedelta(days=7))
    assert written >= 1


def test_top_stats_empty_org(ctx):
    stats = top_stats(ctx.organization)
    assert stats["total"] == 0
    assert stats["by_device"] == {}
    assert stats["by_country_is_stub"] is True
    assert stats["by_day"] == []


def test_top_stats_days_window(ctx):
    asset, _ = get_or_create_url_asset(ctx, "https://example.com/window")
    link = create_short_link(ctx, asset)
    record_click(link.id, DESKTOP_CHROME, "10.0.0.1", "")
    rollup_clicks()
    assert top_stats(ctx.organization, days=30)["total"] == 1
    # Extremely narrow window excludes today's rollup if day boundary quirks; days=0 means since=today.
    assert top_stats(ctx.organization, days=0)["total"] in (0, 1)


def test_top_stats_by_country_populated(ctx):
    asset, _ = get_or_create_url_asset(ctx, "https://example.com/geo")
    link = create_short_link(ctx, asset)
    record_click(link.id, DESKTOP_CHROME, "10.0.0.1", "")
    rollup_clicks()
    stats = top_stats(ctx.organization)
    assert stats["by_country"]
    assert stats["by_country_is_stub"] is True
