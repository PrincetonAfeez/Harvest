"""API coverage for analytics endpoints."""
import pytest
from django.utils import timezone

from analytics.models import ClickRollup
from organizations.models import TenantContext
from shortlinks.services import create_short_link
from urls.services import get_or_create_url_asset


@pytest.fixture
def short_link(api_client):
    client, user, org, ws = api_client
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://analytics.example/")
    link = create_short_link(TenantContext(org, ws, user), asset)
    return client, user, org, ws, link


def test_analytics_list_returns_top_stats_with_stub_flag(api_client, short_link):
    client, user, org, ws, link = short_link
    ClickRollup.objects.create(
        organization=org,
        short_link=link,
        day=timezone.localdate(),
        device="desktop",
        browser="Chrome",
        country="US",
        count=3,
    )

    resp = client.get("/api/v1/analytics/")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 3
    assert data["by_device"]["desktop"] == 3
    assert data["by_country"]["US"] == 3
    assert data["by_country_is_stub"] is True
    assert isinstance(data["by_day"], list)


def test_analytics_list_filters_by_short_link(api_client, short_link):
    client, user, org, ws, link = short_link
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://analytics.example/b")
    other = create_short_link(TenantContext(org, ws, user), asset)
    ClickRollup.objects.create(
        organization=org, short_link=link, day=timezone.localdate(), device="desktop", count=2
    )
    ClickRollup.objects.create(
        organization=org, short_link=other, day=timezone.localdate(), device="mobile", count=5
    )

    resp = client.get(f"/api/v1/analytics/?short_link={link.id}")
    assert resp.status_code == 200
    assert resp.json()["total"] == 2
    assert resp.json()["by_country_is_stub"] is True


def test_click_rollups_list(api_client, short_link):
    client, user, org, ws, link = short_link
    ClickRollup.objects.create(
        organization=org,
        short_link=link,
        day=timezone.localdate(),
        device="mobile",
        browser="Safari",
        country="GB",
        count=1,
    )

    resp = client.get("/api/v1/click-rollups/")
    assert resp.status_code == 200
    results = resp.json()["results"] if "results" in resp.json() else resp.json()
    assert len(results) >= 1
    assert any(row["short_link"] == link.id and row["device"] == "mobile" for row in results)


def test_click_rollups_are_read_only(api_client, short_link):
    client, user, org, ws, link = short_link
    resp = client.post(
        "/api/v1/click-rollups/",
        {
            "short_link": link.id,
            "day": str(timezone.localdate()),
            "device": "desktop",
            "count": 1,
        },
        format="json",
    )
    assert resp.status_code == 405
