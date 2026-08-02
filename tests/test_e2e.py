"""End-to-end golden paths through the real service stack against a live server."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from audit.models import DomainEvent
from fetching import fetcher as fetcher_mod
from fetching.fetcher import ip_is_blocked
from fetching.models import FetchSnapshot
from jobs.models import JobRun
from jobs.tasks import enrich_url_asset
from metadata.models import ContentSnapshot, MetadataSnapshot
from monitoring.models import HealthMonitor, Incident, MonitorCheck
from monitoring.services import run_monitor_check
from organizations.models import Membership, Organization, TenantContext, Workspace
from redirects.models import RedirectTrace
from shortlinks.services import create_short_link
from urls.services import get_or_create_url_asset

HTML = b"<html><head><title>Live Page</title><meta name='description' content='d'>" \
       b"<link rel='canonical' href='http://x/'></head><body><h1>Hi</h1>" \
       b"<a href='http://other.example/x'>o</a><a href='/rel'>r</a></body></html>"
RSS = b"<?xml version='1.0'?><rss><channel><item><guid>g1</guid><title>One</title>" \
      b"<link>http://e/1</link><description>a</description></item></channel></rss>"


class _H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/ok":
            self.send_response(200); self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(HTML))); self.end_headers(); self.wfile.write(HTML)
        elif self.path == "/500":
            self.send_response(500); self.end_headers()
        elif self.path == "/feed":
            self.send_response(200); self.send_header("Content-Type", "application/rss+xml")
            self.send_header("Content-Length", str(len(RSS))); self.end_headers(); self.wfile.write(RSS)
        else:
            self.send_response(404); self.end_headers()

    def do_HEAD(self):
        self.send_response(200); self.end_headers()


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _, port = httpd.server_address
    yield f"http://127.0.0.1:{port}"
    httpd.shutdown()


@pytest.fixture
def allow_loopback(monkeypatch):
    monkeypatch.setattr(fetcher_mod, "ip_is_blocked", lambda a: False if a == "127.0.0.1" else ip_is_blocked(a))


@pytest.fixture
def tenant(db):
    user = get_user_model().objects.create_user(username="e2e", password="pw")
    org = Organization.objects.create(name="E2E", slug="e2e")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    return user, org, ws


def test_enrichment_pipeline(server, allow_loopback, tenant):
    user, org, ws = tenant
    ctx = TenantContext(org, ws, user)
    asset, _ = get_or_create_url_asset(ctx, f"{server}/ok")
    job = JobRun.objects.create(organization=org, workspace=ws, job_type="url_enrichment",
                                target_type="URLAsset", target_id=str(asset.id))
    enrich_url_asset.apply(args=[job.id, asset.id])

    job.refresh_from_db()
    assert job.status == JobRun.Status.SUCCEEDED
    assert job.finished_at is not None
    fs = FetchSnapshot.objects.get(url_asset=asset)
    assert fs.status_code == 200
    meta = MetadataSnapshot.objects.get(url_asset=asset)
    assert meta.title == "Live Page"
    content = ContentSnapshot.objects.get(url_asset=asset)
    assert content.link_counts == {"internal": 1, "external": 1}
    assert RedirectTrace.objects.filter(url_asset=asset).exists()
    assert DomainEvent.objects.filter(event_type="URLAssetCreated").exists()
    assert DomainEvent.objects.filter(event_type="MetadataExtracted").exists()


def test_monitor_incident_lifecycle(server, allow_loopback, tenant):
    user, org, ws = tenant
    down_asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), f"{server}/500")
    monitor = HealthMonitor.objects.create(
        organization=org, workspace=ws, url_asset=down_asset, name="m",
        next_check_at=timezone.now(), failure_threshold=2, recovery_threshold=1,
    )
    t0 = timezone.now()
    run_monitor_check(monitor.id, t0.isoformat())
    run_monitor_check(monitor.id, (t0 + timezone.timedelta(seconds=1)).isoformat())
    checks = MonitorCheck.objects.filter(monitor=monitor)
    assert checks.count() == 2
    assert all(c.result == MonitorCheck.Result.DOWN for c in checks)
    assert Incident.objects.filter(monitor=monitor, status=Incident.Status.OPEN).exists()

    # Recovery: point the monitor at a healthy URL and check once.
    ok_asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), f"{server}/ok")
    HealthMonitor.objects.filter(id=monitor.id).update(url_asset=ok_asset)
    run_monitor_check(monitor.id, (t0 + timezone.timedelta(seconds=2)).isoformat())
    assert not Incident.objects.filter(monitor=monitor, status=Incident.Status.OPEN).exists()
    assert Incident.objects.filter(monitor=monitor, status=Incident.Status.RESOLVED).exists()


def test_shortlink_redirect_and_click(server, allow_loopback, tenant):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), f"{server}/ok")
    link = create_short_link(TenantContext(org, ws, user), asset)
    resp = Client().get(reverse("shortlink-redirect", args=[link.short_code]), HTTP_USER_AGENT="Mozilla/5.0")
    assert resp.status_code == 302
    assert resp["Location"] == asset.normalized_url
    # The redirect view enqueues the click task (eager in tests) — one real click.
    link.refresh_from_db()
    assert link.click_count == 1


def test_feed_poll_pipeline(server, allow_loopback, tenant):
    user, org, ws = tenant
    from feeds.models import FeedItem, FeedSubscription
    from feeds.tasks import poll_feed

    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), f"{server}/feed")
    sub = FeedSubscription.objects.create(organization=org, workspace=ws, url_asset=asset, next_poll_at=timezone.now())
    poll_feed.apply(args=[sub.id])
    assert FeedItem.objects.filter(subscription=sub, guid="g1").exists()
    assert DomainEvent.objects.filter(event_type="FeedItemDiscovered").exists()
    sub.refresh_from_db()
    assert sub.last_success_at is not None
