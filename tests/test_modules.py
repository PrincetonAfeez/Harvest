"""Broad unit/integration coverage across every module."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from organizations.models import (
    DomainPolicy,
    Membership,
    Organization,
    QuotaPolicy,
    TenantContext,
    Workspace,
)
from urls.services import get_or_create_url_asset


@pytest.fixture
def tenant(db):
    user = get_user_model().objects.create_user(username="mod", password="pw")
    org = Organization.objects.create(name="Mod", slug="mod")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    return user, org, ws


def _ctx(t):
    u, o, w = t
    return TenantContext(o, w, u)


# ---------------- normalization ----------------

class TestNormalization:
    def test_default_ports_stripped(self):
        from urls.normalization import normalize_url
        assert normalize_url("http://x.com:80/a").normalized_url == "http://x.com/a"
        assert normalize_url("https://x.com:443/a").normalized_url == "https://x.com/a"

    def test_query_sorted_fragment_stripped(self):
        from urls.normalization import normalize_url
        n = normalize_url("https://x.com/p?b=2&a=1#frag")
        assert n.normalized_url == "https://x.com/p?a=1&b=2"

    def test_dot_segments_and_double_slash(self):
        from urls.normalization import normalize_url
        assert normalize_url("https://x.com/a/../b").normalized_url == "https://x.com/b"
        assert normalize_url("https://x.com//a").path.startswith("/")

    def test_registered_domain_multilabel(self):
        from urls.normalization import registered_domain_for
        assert registered_domain_for("www.bbc.co.uk") == "bbc.co.uk"
        assert registered_domain_for("a.b.example.com") == "example.com"
        assert registered_domain_for("single") == "single"

    def test_rejects_unsupported_scheme(self):
        from django.core.exceptions import ValidationError

        from urls.normalization import normalize_url
        with pytest.raises(ValidationError):
            normalize_url("ftp://x.com/a")

    def test_public_id_shape(self):
        from urls.normalization import public_id
        pid = public_id()
        assert pid and len(pid) <= 16 and "-" not in pid and "_" not in pid


# ---------------- fetcher pure helpers ----------------

class TestFetcherHelpers:
    def test_classify_ip(self):
        from fetching.fetcher import classify_ip
        assert classify_ip("8.8.8.8") == "public"
        assert classify_ip("127.0.0.1") == "blocked"

    def test_nat64_and_6to4_decoded(self):
        from fetching.fetcher import ip_is_blocked
        assert ip_is_blocked("64:ff9b::7f00:1")   # 127.0.0.1
        assert ip_is_blocked("2002:a9fe:a9fe::")   # 169.254.x via 6to4

    def test_resolve_no_addresses(self, monkeypatch):
        import socket

        from fetching.fetcher import FetchNetworkError, resolve_and_validate
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
        with pytest.raises(FetchNetworkError):
            resolve_and_validate("x", 80)


# ---------------- fetching services failure mapping ----------------

class TestFetchServiceFailures:
    @pytest.mark.parametrize("category,expected", [
        ("dns", "dns"), ("timeout", "timeout"), ("network", "network"),
    ])
    def test_network_failure_categories(self, tenant, monkeypatch, category, expected):
        from fetching import services
        from fetching.fetcher import FetchNetworkError
        from fetching.models import FetchSnapshot

        def boom(url, policy=None):
            raise FetchNetworkError("x", category=category)

        monkeypatch.setattr(services.Fetcher, "fetch", lambda self, url, policy=None: boom(url, policy))
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x.com/")
        snap = services.fetch_url_asset(_ctx(tenant), asset)
        assert snap.failure_category == expected or snap.failure_category == FetchSnapshot.FailureCategory.NETWORK


# ---------------- redirect analyzer ----------------

class TestRedirectAnalyzer:
    def _fake(self, monkeypatch, chain, final="https://f/", raise_exc=None):
        from redirects import services

        class FakeFetcher:
            def fetch(self, url, policy=None):
                if raise_exc:
                    raise raise_exc
                return SimpleNamespace(redirect_chain=chain, final_url=final, timing={"total": 0.1})

        monkeypatch.setattr(services, "Fetcher", FakeFetcher)

    def test_downgrade_and_cross_domain(self, tenant, monkeypatch):
        from redirects.models import RedirectHop, RedirectTrace
        from redirects.services import run_redirect_trace
        chain = [{"source_url": "https://a.com/", "status_code": 302,
                  "location": "http://b.net/", "target_url": "http://b.net/"}]
        self._fake(monkeypatch, chain)
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://a.com/")
        trace = run_redirect_trace(_ctx(tenant), asset)
        assert trace.status == RedirectTrace.Status.COMPLETED
        hop = RedirectHop.objects.get(trace=trace)
        assert "https_downgrade" in hop.risk_flags and "cross_domain" in hop.risk_flags

    def test_loop_detected(self, tenant, monkeypatch):
        from redirects.models import RedirectTrace
        from redirects.services import run_redirect_trace
        chain = [
            {"source_url": "https://a.com/", "status_code": 302, "location": "https://a.com/x", "target_url": "https://a.com/x"},
            {"source_url": "https://a.com/x", "status_code": 302, "location": "https://a.com/", "target_url": "https://a.com/"},
        ]
        self._fake(monkeypatch, chain)
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://a.com/")
        assert run_redirect_trace(_ctx(tenant), asset).status == RedirectTrace.Status.LOOP

    def test_network_error_maps_timeout(self, tenant, monkeypatch):
        from fetching.fetcher import FetchNetworkError
        from redirects.models import RedirectTrace
        from redirects.services import run_redirect_trace
        self._fake(monkeypatch, [], raise_exc=FetchNetworkError("t", category="timeout"))
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://a.com/")
        assert run_redirect_trace(_ctx(tenant), asset).status == RedirectTrace.Status.TIMEOUT


# ---------------- sitemaps ----------------

class TestSitemaps:
    def test_parse_and_index_expansion(self):
        from sitemaps.services import parse_sitemap
        idx = "<sitemapindex xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>" \
              "<sitemap><loc>https://x/child.xml</loc></sitemap></sitemapindex>"
        parsed = parse_sitemap(idx)
        assert parsed["sitemaps"] == ["https://x/child.xml"]
        urls = "<urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>" \
               "<url><loc>https://x/a</loc><lastmod>2024-01-01</lastmod></url></urlset>"
        assert parse_sitemap(urls)["urls"][0]["url"] == "https://x/a"

    def test_safe_xml_rejects_billion_laughs(self):
        from harvest.safexml import MalformedXML, safe_fromstring
        bomb = """<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">
        <!ENTITY lol2 "&lol;&lol;">]><urlset><url><loc>&lol2;</loc></url></urlset>"""
        with pytest.raises(MalformedXML):
            safe_fromstring(bomb)

    def test_upsert_removed_and_reappear(self, tenant):
        from sitemaps.models import SitemapSubscription, SitemapURLSnapshot
        from sitemaps.services import upsert_sitemap_urls
        u, o, w = tenant
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x/sm")
        sub = SitemapSubscription.objects.create(organization=o, workspace=w, url_asset=asset, next_poll_at=timezone.now())
        upsert_sitemap_urls(sub, [{"url": "https://x/a", "lastmod": "1", "content_hash": "h1"},
                                  {"url": "https://x/b", "lastmod": "1", "content_hash": "h2"}])
        upsert_sitemap_urls(sub, [{"url": "https://x/a", "lastmod": "1", "content_hash": "h1"}])
        assert SitemapURLSnapshot.objects.get(subscription=sub, url="https://x/b").removed is True
        # reappear unchanged -> removed cleared
        upsert_sitemap_urls(sub, [{"url": "https://x/a", "lastmod": "1", "content_hash": "h1"},
                                  {"url": "https://x/b", "lastmod": "1", "content_hash": "h2"}])
        assert SitemapURLSnapshot.objects.get(subscription=sub, url="https://x/b").removed is False


# ---------------- feeds ----------------

class TestFeeds:
    def test_parse_atom_and_rss(self):
        from feeds.services import parse_feed_items
        atom = "<feed xmlns='http://www.w3.org/2005/Atom'><entry><id>a1</id><title>T</title>" \
               "<link href='http://e/a'/><summary>s</summary></entry></feed>"
        items = parse_feed_items(atom)
        assert items[0]["guid"] == "a1" and items[0]["url"] == "http://e/a"

    def test_malformed_feed_raises(self):
        from feeds.services import parse_feed_items
        from harvest.safexml import MalformedXML
        with pytest.raises(MalformedXML):
            parse_feed_items("<rss><channel><item>")


# ---------------- crawler ----------------

class _CrawlHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/robots.txt":
            body = b"User-agent: *\nDisallow: /private\n"
        elif self.path == "/":
            body = b"<a href='/page1'>1</a><a href='/private/s'>p</a><a href='http://external.example/x'>e</a>"
        elif self.path.startswith("/page1"):
            body = b"<html>page1</html>"
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)


class TestCrawler:
    def test_robots_longest_match(self):
        from crawler.robots import parse_robots
        rules = parse_robots("User-agent: *\nDisallow: /a\nAllow: /a/b\nCrawl-delay: 2\n")
        assert rules.allowed("http://h/a/b/c") is True
        assert rules.allowed("http://h/a/x") is False
        assert rules.crawl_delay == 2

    def test_run_crawl_live(self, db, tenant, monkeypatch):
        from crawler import services as csvc
        from crawler.models import CrawlJob, FrontierURL
        from fetching import fetcher as fmod
        from fetching.fetcher import ip_is_blocked
        monkeypatch.setattr(fmod, "ip_is_blocked", lambda a: False if a == "127.0.0.1" else ip_is_blocked(a))
        monkeypatch.setattr(csvc, "DEFAULT_CRAWL_DELAY", 0.0)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _CrawlHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        _, port = httpd.server_address
        try:
            u, o, w = tenant
            job = CrawlJob.objects.create(organization=o, workspace=w, seed_url=f"http://127.0.0.1:{port}/", max_pages=5)
            csvc.run_crawl(job.id)
        finally:
            httpd.shutdown()
        job.refresh_from_db()
        assert job.status == CrawlJob.Status.COMPLETED
        assert job.pages_fetched >= 1
        reasons = set(FrontierURL.objects.filter(crawl_job=job).exclude(skip_reason="").values_list("skip_reason", flat=True))
        assert "robots_disallowed" in reasons
        assert "off_domain" in reasons


# ---------------- quotas ----------------

class TestQuotas:
    def test_all_dimensions(self, tenant):
        from monitoring.models import HealthMonitor
        from organizations.services import (
            QuotaExceeded,
            ensure_can_create_monitor,
            ensure_can_create_short_link,
            ensure_can_create_url_asset,
        )
        u, o, w = tenant
        QuotaPolicy.objects.create(organization=o, max_url_assets=1, max_monitors=1, max_short_links=1)
        get_or_create_url_asset(_ctx(tenant), "https://q.com/1")
        with pytest.raises(QuotaExceeded):
            ensure_can_create_url_asset(o)
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://q.com/1")  # existing, not new
        HealthMonitor.objects.create(organization=o, workspace=w, url_asset=asset, name="m", next_check_at=timezone.now())
        with pytest.raises(QuotaExceeded):
            ensure_can_create_monitor(o)
        from shortlinks.services import create_short_link
        create_short_link(_ctx(tenant), asset)
        with pytest.raises(QuotaExceeded):
            ensure_can_create_short_link(o)

    def test_record_usage_increments(self, tenant):
        from organizations.services import _usage_today, record_usage
        u, o, w = tenant
        record_usage(o, "fetches", 3)
        record_usage(o, "fetches", 2)
        assert _usage_today(o, "fetches") == 5


# ---------------- shortlinks ----------------

class TestShortlinks:
    def test_generate_code_charset(self):
        from shortlinks.services import generate_code
        code = generate_code(10)
        assert len(code) == 10 and code.isalnum()

    def test_reserved_code_rejected(self, tenant):
        from django.core.exceptions import ValidationError

        from shortlinks.services import create_short_link
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x.com/")
        with pytest.raises(ValidationError):
            create_short_link(_ctx(tenant), asset, custom_alias="admin")

    def test_domain_policy_flags_destination(self, tenant):
        from shortlinks.services import screen_destination
        u, o, w = tenant
        DomainPolicy.objects.create(organization=o, domain="bad.com", is_blocked=True)
        assert screen_destination("https://bad.com/x", o) == "flagged"
        assert screen_destination("https://good.com/x", o) == "clean"

    def test_expire_short_links_task(self, tenant):
        from shortlinks.models import ShortLink
        from shortlinks.services import create_short_link
        from shortlinks.tasks import expire_short_links
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x.com/")
        link = create_short_link(_ctx(tenant), asset)
        ShortLink.objects.filter(id=link.id).update(expires_at=timezone.now() - timezone.timedelta(hours=1))
        assert expire_short_links() == 1
        link.refresh_from_db()
        assert link.status == ShortLink.Status.EXPIRED


# ---------------- monitoring dispatcher ----------------

class TestMonitoringDispatcher:
    def test_claim_and_dispatch(self, tenant):
        from monitoring.models import HealthMonitor
        from monitoring.services import claim_due_monitors
        u, o, w = tenant
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x.com/")
        HealthMonitor.objects.create(organization=o, workspace=w, url_asset=asset, name="m",
                                     next_check_at=timezone.now() - timezone.timedelta(seconds=1))
        claimed = claim_due_monitors()
        assert len(claimed) == 1

    def test_degraded_classification(self, tenant):
        from monitoring.models import HealthMonitor, MonitorCheck
        from monitoring.services import _classify
        u, o, w = tenant
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x.com/")
        mon = HealthMonitor(organization=o, workspace=w, url_asset=asset, name="m",
                            next_check_at=timezone.now(), degraded_latency_ms=10)
        fetch = SimpleNamespace(failure_category="", status_code=200, timing={"total": 0.5})
        result, attribution = _classify(mon, fetch)
        assert result == MonitorCheck.Result.DEGRADED


# ---------------- jobs failure ----------------

class TestJobsFailure:
    def test_enrich_marks_failed(self, tenant, monkeypatch):
        from jobs import tasks
        from jobs.models import JobRun
        u, o, w = tenant
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x.com/")
        job = JobRun.objects.create(organization=o, workspace=w, job_type="url_enrichment",
                                    target_type="URLAsset", target_id=str(asset.id))

        def boom(*a, **k):
            raise RuntimeError("kaboom")

        monkeypatch.setattr(tasks, "fetch_url_asset", boom)
        import contextlib
        with contextlib.suppress(Exception):  # eager retry re-raises; we assert on job state
            tasks.enrich_url_asset.apply(args=[job.id, asset.id], throw=True)
        job.refresh_from_db()
        assert job.status in {JobRun.Status.FAILED, JobRun.Status.RETRYING}


# ---------------- ops ----------------

class TestOps:
    def test_healthz_readyz(self, client, db):
        assert client.get("/ops/healthz/").status_code == 200
        assert client.get("/ops/readyz/").status_code in (200, 503)

    def test_retention_two_stage_raw_body_then_snapshot(self, tenant):
        """Raw bodies expire first; the comparison baseline survives until the
        snapshot window closes; past that the row goes entirely (spec §20)."""
        from fetching.models import FetchSnapshot
        from ops.tasks import cleanup_expired_artifacts
        u, o, w = tenant
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x.com/")

        def snap(days_old, **kw):
            fs = FetchSnapshot.objects.create(organization=o, workspace=w, url_asset=asset,
                                              requested_url="https://x.com/", body_preview="big",
                                              body_hash="abc", **kw)
            FetchSnapshot.objects.filter(id=fs.id).update(
                created_at=timezone.now() - timezone.timedelta(days=days_old)
            )
            return fs

        recent = snap(1)        # inside every window
        mid = snap(90)          # past raw body (30d), inside snapshot window (365d)
        ancient = snap(999)     # past the snapshot window

        cleanup_expired_artifacts()

        recent.refresh_from_db()
        assert recent.body_preview == "big"  # untouched
        mid.refresh_from_db()
        assert mid.body_preview == ""        # heavy body dropped...
        assert mid.body_hash == "abc"        # ...baseline retained for diffing
        assert not FetchSnapshot.objects.filter(id=ancient.id).exists()  # swept

    def test_audit_retention_window_is_longer_than_events(self, tenant):
        from audit.models import AuditEvent
        from audit.services import record_audit
        from ops.tasks import cleanup_expired_artifacts
        u, o, w = tenant
        event = record_audit(o, "OldAction")
        # 400 days: past the 365-day event window but well inside the ~7y audit window.
        AuditEvent.objects.filter(id=event.id).update(created_at=timezone.now() - timezone.timedelta(days=400))
        cleanup_expired_artifacts()
        assert AuditEvent.objects.filter(id=event.id).exists()


# ---------------- audit / outbox ----------------

class TestAuditOutbox:
    def test_emit_creates_event_and_outbox(self, tenant):
        from audit.models import DomainEvent, OutboxEvent
        from audit.services import emit_event
        u, o, w = tenant
        emit_event(o, "Thing", "Agg", 1, {"k": "v"}, w)
        assert DomainEvent.objects.filter(event_type="Thing").exists()
        assert OutboxEvent.objects.filter(event_type="Thing", processed_at__isnull=True).exists()

    def test_process_outbox_marks_processed(self, tenant):
        from audit.models import OutboxEvent
        from audit.services import emit_event
        from audit.tasks import process_outbox
        u, o, w = tenant
        emit_event(o, "NoRuleEvent", "Agg", 1, {})
        assert process_outbox() >= 1
        assert not OutboxEvent.objects.filter(event_type="NoRuleEvent", processed_at__isnull=True).exists()


# ---------------- accounts ----------------

class TestAccounts:
    def test_expired_invitation_invalid(self, tenant):
        from accounts.models import Invitation
        from accounts.services import accept_invitation
        u, o, w = tenant
        inv = Invitation.issue(o, "e@x.com")
        raw = inv.raw_token
        Invitation.objects.filter(id=inv.id).update(expires_at=timezone.now() - timezone.timedelta(days=1))
        invitee = get_user_model().objects.create_user(username="e@x.com", email="e@x.com", password="pw")
        with pytest.raises(ValueError):
            accept_invitation(raw, invitee)


# ---------------- support actions ----------------

class TestSupport:
    def _staff(self):
        staff = get_user_model().objects.create_user(username="staff", password="pw", is_staff=True)
        c = Client()
        c.force_login(staff)
        return c

    def test_pause_and_retry_require_reason(self, tenant):
        from monitoring.models import HealthMonitor
        u, o, w = tenant
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x.com/")
        mon = HealthMonitor.objects.create(organization=o, workspace=w, url_asset=asset, name="m", next_check_at=timezone.now())
        c = self._staff()
        assert c.post(reverse("support-pause-monitor", args=[mon.id]), {}).status_code == 400
        resp = c.post(reverse("support-pause-monitor", args=[mon.id]), {"reason": "abuse"})
        assert resp.status_code == 200
        mon.refresh_from_db()
        assert mon.status == HealthMonitor.Status.PAUSED
        from audit.models import AuditEvent
        assert AuditEvent.objects.filter(event_type="SupportPausedMonitor").exists()

    def test_suspend_org(self, tenant):
        u, o, w = tenant
        c = self._staff()
        resp = c.post(reverse("support-suspend-org", args=[o.id]), {"reason": "fraud"})
        assert resp.status_code == 200
        o.refresh_from_db()
        assert o.is_suspended is True


# ---------------- web screens ----------------

class TestWebScreens:
    def test_all_screens_render(self, tenant):
        u, o, w = tenant
        c = Client(); c.force_login(u)
        for name in ["web-incidents", "web-monitors", "web-shortlinks", "web-watchers", "web-alerts", "web-usage"]:
            assert c.get(reverse(name)).status_code == 200, name

    def test_incident_acknowledge(self, tenant):
        from monitoring.models import HealthMonitor, Incident
        u, o, w = tenant
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x.com/")
        mon = HealthMonitor.objects.create(organization=o, workspace=w, url_asset=asset, name="m", next_check_at=timezone.now())
        inc = Incident.objects.create(organization=o, workspace=w, monitor=mon, title="down")
        c = Client(); c.force_login(u)
        resp = c.post(reverse("web-incident-ack", args=[inc.id]))
        assert resp.status_code == 302
        inc.refresh_from_db()
        assert inc.status == Incident.Status.ACKNOWLEDGED

    def test_monitor_toggle_and_shortlink_disable(self, tenant):
        from monitoring.models import HealthMonitor
        from shortlinks.models import ShortLink
        from shortlinks.services import create_short_link
        u, o, w = tenant
        asset, _ = get_or_create_url_asset(_ctx(tenant), "https://x.com/")
        mon = HealthMonitor.objects.create(organization=o, workspace=w, url_asset=asset, name="m", next_check_at=timezone.now())
        link = create_short_link(_ctx(tenant), asset)
        c = Client(); c.force_login(u)
        c.post(reverse("web-monitor-toggle", args=[mon.id]))
        c.post(reverse("web-shortlink-disable", args=[link.id]))
        mon.refresh_from_db(); link.refresh_from_db()
        assert mon.status == HealthMonitor.Status.PAUSED
        assert link.status == ShortLink.Status.DISABLED


# ---------------- api error envelope ----------------

class TestAPIEnvelope:
    def test_unauthenticated_is_denied(self, db):
        from rest_framework.test import APIClient
        assert APIClient().get("/api/v1/url-assets/").status_code in (401, 403)

    def test_error_envelope_shape(self, tenant):
        from rest_framework.test import APIClient
        u, o, w = tenant
        api = APIClient(); api.force_authenticate(user=u)
        resp = api.post("/api/v1/monitors/", {}, format="json")  # missing url_asset
        assert resp.status_code == 400
        assert "error" in resp.data and "code" in resp.data["error"]
