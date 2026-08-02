"""Live delivery of alerts: real SMTP (locmem) capture and a real webhook socket."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings

from alerts.models import AlertDelivery, AlertRule
from alerts.services import deliver_for_event, sign_payload
from fetching import fetcher as fetcher_mod
from fetching.fetcher import ip_is_blocked
from organizations.models import Organization

_received = {}


class _Hook(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        _received["body"] = self.rfile.read(length)
        _received["sig"] = self.headers.get("X-Harvest-Signature")
        _received["ctype"] = self.headers.get("Content-Type")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")


@pytest.fixture(scope="module")
def hook_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _, port = httpd.server_address
    yield f"http://127.0.0.1:{port}/hook"
    httpd.shutdown()


@pytest.fixture
def org(db):
    user = get_user_model().objects.create_user(username="ad", password="pw")
    return Organization.objects.create(name="Ad", slug="ad"), user


@pytest.fixture
def allow_loopback(monkeypatch):
    monkeypatch.setattr(
        fetcher_mod, "ip_is_blocked", lambda a: False if a == "127.0.0.1" else ip_is_blocked(a)
    )


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_email_alert_actually_sent(org):
    organization, _ = org
    AlertRule.objects.create(organization=organization, name="e", event_type="URLDown", destination="ops@example.com")
    sent = deliver_for_event(organization, "URLDown", {"monitor": 1}, dedupe_key="e1")
    assert sent == 1
    assert len(mail.outbox) == 1
    assert "URLDown" in mail.outbox[0].subject
    assert AlertDelivery.objects.get(dedupe_key="e1").status == AlertDelivery.Status.SENT


def test_webhook_alert_delivered_and_signed(org, hook_server, allow_loopback):
    _received.clear()
    organization, _ = org
    AlertRule.objects.create(organization=organization, name="w", event_type="URLDown", destination=hook_server)
    sent = deliver_for_event(organization, "URLDown", {"monitor": 7}, dedupe_key="w1")
    assert sent == 1
    assert _received.get("ctype") == "application/json"
    # Signature must match HMAC of the exact delivered body.
    assert _received["sig"] == f"sha256={sign_payload(_received['body'])}"
    delivery = AlertDelivery.objects.get(dedupe_key="w1")
    assert delivery.status == AlertDelivery.Status.SENT
    assert delivery.delivered_at is not None


def test_webhook_to_internal_ip_is_blocked(org):
    organization, _ = org
    AlertRule.objects.create(
        organization=organization, name="bad", event_type="URLDown",
        destination="http://169.254.169.254/hook",
    )
    sent = deliver_for_event(organization, "URLDown", {"x": 1}, dedupe_key="b1")
    assert sent == 0
    delivery = AlertDelivery.objects.get(dedupe_key="b1")
    assert delivery.status == AlertDelivery.Status.FAILED
    assert delivery.next_attempt_at is not None  # scheduled for retry, not lost


def test_failed_delivery_retry_path(org):
    organization, _ = org
    AlertRule.objects.create(
        organization=organization, name="bad2", event_type="URLDown",
        destination="http://169.254.169.254/hook",
    )
    deliver_for_event(organization, "URLDown", {"x": 1}, dedupe_key="b2")
    d = AlertDelivery.objects.get(dedupe_key="b2")
    assert d.attempts == 1
    from alerts.services import retry_failed_deliveries

    # Force it due, then retry — still fails (internal IP) and increments attempts.
    AlertDelivery.objects.filter(pk=d.pk).update(next_attempt_at=d.failed_at)
    retry_failed_deliveries()
    d.refresh_from_db()
    assert d.attempts == 2
