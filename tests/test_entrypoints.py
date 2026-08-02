"""Celery task entry points and the seed_demo management command."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.utils import timezone

from fetching import fetcher as fetcher_mod
from fetching.fetcher import ip_is_blocked
from organizations.models import Membership, Organization, TenantContext, Workspace
from urls.services import get_or_create_url_asset


@pytest.fixture
def tenant(db):
    user = get_user_model().objects.create_user(username="ep", password="pw")
    org = Organization.objects.create(name="Ep", slug="ep")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    return user, org, ws


@pytest.fixture
def allow_loopback(monkeypatch):
    monkeypatch.setattr(fetcher_mod, "ip_is_blocked", lambda a: False if a == "127.0.0.1" else ip_is_blocked(a))


def test_seed_demo_command(db):
    call_command("seed_demo")
    org = Organization.objects.get(slug="demo")
    assert org.health_monitors.exists()
    assert org.short_links.exists()
    # Idempotent: re-running must not error.
    call_command("seed_demo")


def test_monitor_dispatcher_enqueues(tenant, monkeypatch):
    from monitoring import tasks
    from monitoring.models import HealthMonitor
    calls = []
    monkeypatch.setattr(tasks.monitor_check, "delay", lambda *a: calls.append(a))
    u, o, w = tenant
    asset, _ = get_or_create_url_asset(TenantContext(o, w, u), "https://x.com/")
    HealthMonitor.objects.create(organization=o, workspace=w, url_asset=asset, name="m",
                                 next_check_at=timezone.now() - timezone.timedelta(seconds=1))
    assert tasks.dispatch_due_monitor_checks() == 1
    assert len(calls) == 1
    assert tasks.reap_stuck_monitors() == 0  # nothing stuck long enough


def test_feed_and_sitemap_dispatchers(tenant, monkeypatch):
    from feeds import tasks as ftasks
    from feeds.models import FeedSubscription
    from sitemaps import tasks as stasks
    from sitemaps.models import SitemapSubscription
    fcalls, scalls = [], []
    monkeypatch.setattr(ftasks.poll_feed, "delay", lambda *a: fcalls.append(a))
    monkeypatch.setattr(stasks.poll_sitemap, "delay", lambda *a: scalls.append(a))
    u, o, w = tenant
    a1, _ = get_or_create_url_asset(TenantContext(o, w, u), "https://x.com/f")
    a2, _ = get_or_create_url_asset(TenantContext(o, w, u), "https://x.com/s")
    FeedSubscription.objects.create(organization=o, workspace=w, url_asset=a1, next_poll_at=timezone.now() - timezone.timedelta(seconds=1))
    SitemapSubscription.objects.create(organization=o, workspace=w, url_asset=a2, next_poll_at=timezone.now() - timezone.timedelta(seconds=1))
    assert ftasks.dispatch_due_feed_polls() == 1 and len(fcalls) == 1
    assert stasks.dispatch_due_sitemap_polls() == 1 and len(scalls) == 1
    assert ftasks.reap_stuck_feeds() == 0
    assert stasks.reap_stuck_sitemaps() == 0


class _SitemapHandler(BaseHTTPRequestHandler):
    index = b"<sitemapindex xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'><sitemap><loc>%s</loc></sitemap></sitemapindex>"
    child = b"<urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'><url><loc>https://e/a</loc><lastmod>2024</lastmod></url></urlset>"

    def log_message(self, *a):
        pass

    def do_GET(self):
        host = self.headers.get("Host")
        if self.path == "/sitemap.xml":
            body = self.index % f"http://{host}/child.xml".encode()
        elif self.path == "/child.xml":
            body = self.child
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)


def test_sitemap_poll_live_index_expansion(tenant, allow_loopback):
    from sitemaps.models import SitemapSubscription, SitemapURLSnapshot
    from sitemaps.tasks import poll_sitemap
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _SitemapHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _, port = httpd.server_address
    try:
        u, o, w = tenant
        asset, _ = get_or_create_url_asset(TenantContext(o, w, u), f"http://127.0.0.1:{port}/sitemap.xml")
        sub = SitemapSubscription.objects.create(organization=o, workspace=w, url_asset=asset, next_poll_at=timezone.now())
        poll_sitemap.apply(args=[sub.id])
    finally:
        httpd.shutdown()
    # The child sitemap's URL was discovered through index expansion.
    assert SitemapURLSnapshot.objects.filter(subscription=sub, url="https://e/a").exists()
    sub.refresh_from_db()
    assert sub.last_success_at is not None


def test_crawl_site_task(tenant, monkeypatch):
    from crawler import tasks as ctasks
    called = {}
    monkeypatch.setattr(ctasks, "run_crawl", lambda job_id: called.setdefault("id", job_id))
    ctasks.crawl_site.apply(args=[123])
    assert called["id"] == 123
