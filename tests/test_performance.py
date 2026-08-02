"""Performance guards: query-count stability (no N+1) and latency measurement."""
import time

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from monitoring.models import HealthMonitor
from organizations.models import Membership, Organization, TenantContext, Workspace
from shortlinks.services import create_short_link
from urls.services import get_or_create_url_asset


@pytest.fixture
def tenant(db):
    user = get_user_model().objects.create_user(username="perf", password="pw")
    org = Organization.objects.create(name="Perf", slug="perf")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    return user, org, ws


def _seed_assets(org, ws, user, n):
    for i in range(n):
        get_or_create_url_asset(TenantContext(org, ws, user), f"https://example.com/{i}")


def _count(client, url):
    with CaptureQueriesContext(connection) as ctx:
        resp = client.get(url)
    assert resp.status_code == 200, url
    return len(ctx.captured_queries)


def test_dashboard_no_n_plus_1(tenant):
    user, org, ws = tenant
    client = Client()
    client.force_login(user)
    # Warm session org picker so the cold first hit is not compared to a warm one.
    assert client.get(reverse("web-dashboard")).status_code == 200
    _seed_assets(org, ws, user, 5)
    q_small = _count(client, reverse("web-dashboard"))
    _seed_assets(org, ws, user, 55)  # 60 total
    q_large = _count(client, reverse("web-dashboard"))
    # Query count must not grow with the number of rows rendered.
    assert q_large == q_small, f"N+1 on dashboard: {q_small} -> {q_large}"


def test_asset_detail_no_n_plus_1(tenant):
    user, org, ws = tenant
    client = Client()
    client.force_login(user)
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://example.com/detail")
    q = _count(client, reverse("web-asset-detail", args=[asset.public_id]))
    assert q < 20, f"asset detail used {q} queries"


def test_api_list_no_n_plus_1(tenant):
    user, org, ws = tenant
    api = APIClient()
    api.force_authenticate(user=user)
    _seed_assets(org, ws, user, 5)
    q_small = _count(api, "/api/v1/url-assets/")
    _seed_assets(org, ws, user, 55)
    q_large = _count(api, "/api/v1/url-assets/")
    assert q_large == q_small, f"N+1 on api list: {q_small} -> {q_large}"


def test_monitor_and_shortlink_list_bounded(tenant):
    user, org, ws = tenant
    api = APIClient()
    api.force_authenticate(user=user)
    for i in range(30):
        a, _ = get_or_create_url_asset(TenantContext(org, ws, user), f"https://m.example/{i}")
        HealthMonitor.objects.create(organization=org, workspace=ws, url_asset=a, name=f"m{i}",
                                     next_check_at="2020-01-01T00:00:00Z")
        create_short_link(TenantContext(org, ws, user), a)
    qm = _count(api, "/api/v1/monitors/")
    qs = _count(api, "/api/v1/short-links/")
    assert qm < 15 and qs < 15, f"monitors={qm} shortlinks={qs}"


def test_latency_report(tenant, capsys):
    user, org, ws = tenant
    client = Client()
    client.force_login(user)
    api = APIClient()
    api.force_authenticate(user=user)
    _seed_assets(org, ws, user, 50)

    def timed(fn, url, n=15):
        best = 1e9
        for _ in range(n):
            s = time.perf_counter()
            fn(url)
            best = min(best, (time.perf_counter() - s) * 1000)
        return best

    dash = timed(client.get, reverse("web-dashboard"))
    api_list = timed(api.get, "/api/v1/url-assets/")
    with capsys.disabled():
        print(f"\n[latency] dashboard best={dash:.1f}ms  api-list best={api_list:.1f}ms (test env, SQLite/PG)")
    # Generous ceiling for a test box; real target is <300ms p95 in prod.
    assert dash < 2000 and api_list < 2000
