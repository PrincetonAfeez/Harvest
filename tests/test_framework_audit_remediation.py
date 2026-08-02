"""Framework-audit remediation: password reset, API key expiry, request_id logs, remote JWKS."""
from __future__ import annotations

import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import SSOConnection
from accounts.services import sso_login
from harvest.logging_utils import RequestIDFilter, get_request_id, set_request_id
from organizations.models import Organization, OrganizationAPIKey, Workspace

User = get_user_model()
ISSUER = "https://idp.remote-jwks.test"
CLIENT_ID = "harvest-remote"


@pytest.fixture
def rsa_idp():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_numbers = key.public_key().public_numbers()

    def b64(value: int) -> str:
        import base64

        raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    jwks = {
        "keys": [
            {
                "kty": "RSA",
                "kid": "remote-1",
                "use": "sig",
                "alg": "RS256",
                "n": b64(public_numbers.n),
                "e": b64(public_numbers.e),
            }
        ]
    }
    return {"key": key, "jwks": jwks}


def _id_token(idp, email="user@acme.io"):
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "sub": "sub-1",
        "email": email,
        "email_verified": True,
        "iat": now,
        "exp": now + 300,
    }
    return jwt.encode(claims, idp["key"], algorithm="RS256", headers={"kid": "remote-1"})


def test_password_reset_is_rate_limited(db):
    from django.core.cache import cache
    from django.test import Client

    cache.clear()
    c = Client()
    for _ in range(5):
        assert c.post("/accounts/password_reset/", {"email": "nobody@example.com"}).status_code in (200, 302)
    assert c.post("/accounts/password_reset/", {"email": "nobody@example.com"}).status_code == 429


def test_password_reset_flow_sends_email_and_sets_password(db):
    from django.core.cache import cache

    cache.clear()
    user = User.objects.create_user(username="resetme", email="resetme@example.com", password="old-pass-99")
    c = Client()
    resp = c.get("/accounts/password_reset/")
    assert resp.status_code == 200
    assert b"Reset password" in resp.content

    with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
        mail.outbox.clear()
        resp = c.post("/accounts/password_reset/", {"email": user.email})
        assert resp.status_code == 302
        assert len(mail.outbox) == 1
        body = mail.outbox[0].body
        assert "password_reset_confirm" in body or "/accounts/reset/" in body

        # Extract uid/token from the email link.
        import re

        match = re.search(r"/accounts/reset/([^/]+)/([^/\s]+)/", body)
        assert match, body
        uidb64, token = match.group(1), match.group(2)

        confirm = c.get(f"/accounts/reset/{uidb64}/{token}/")
        assert confirm.status_code == 302  # Django redirects to set-password form
        set_url = confirm["Location"]
        resp = c.post(set_url, {"new_password1": "New-pass-99!", "new_password2": "New-pass-99!"})
        assert resp.status_code in (200, 302)
        user.refresh_from_db()
        assert user.check_password("New-pass-99!")


def test_api_key_expires_and_revoke(db):
    org = Organization.objects.create(name="K", slug="k-exp")
    Workspace.objects.create(organization=org, name="w", slug="w")
    key, raw = OrganizationAPIKey.issue(org, "expiring", ttl_days=365)
    assert key.expires_at is not None
    assert not key.is_expired

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert client.get("/api/v1/url-assets/").status_code == 200

    key.expires_at = timezone.now() - timezone.timedelta(seconds=1)
    key.save(update_fields=["expires_at"])
    assert client.get("/api/v1/url-assets/").status_code == 401

    key2, raw2 = OrganizationAPIKey.issue(org, "live", ttl_days=30)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw2}")
    assert client.get("/api/v1/url-assets/").status_code == 200
    key2.revoke()
    assert client.get("/api/v1/url-assets/").status_code == 401

    rotated, raw3 = OrganizationAPIKey.rotate(key2, ttl_days=30)
    assert rotated.is_active is True
    key2.refresh_from_db()
    assert key2.is_active is False
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw3}")
    assert client.get("/api/v1/url-assets/").status_code == 200


def test_request_id_filter_on_log_records():
    set_request_id("abc123deadbeef")
    record = logging.LogRecord("harvest.test", logging.INFO, __file__, 1, "hello", (), None)
    assert RequestIDFilter().filter(record) is True
    assert record.request_id == "abc123deadbeef"
    set_request_id("")
    assert get_request_id() == ""


@override_settings(HARVEST_REDIRECT_RATE_PER_MIN=2)
def test_public_redirect_rate_limited(owner):
    from django.core.cache import cache
    from django.test import RequestFactory

    from organizations.models import TenantContext
    from shortlinks.redirect import perform_short_link_redirect
    from shortlinks.services import create_short_link
    from urls.services import get_or_create_url_asset

    user, org, ws = owner
    cache.clear()
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://rl.example/")
    sl = create_short_link(TenantContext(org, ws, user), asset)
    rf = RequestFactory()
    assert perform_short_link_redirect(rf.get(f"/r/{sl.short_code}/", REMOTE_ADDR="203.0.113.9"), sl.short_code).status_code != 429
    assert perform_short_link_redirect(rf.get(f"/r/{sl.short_code}/", REMOTE_ADDR="203.0.113.9"), sl.short_code).status_code != 429
    limited = perform_short_link_redirect(rf.get(f"/r/{sl.short_code}/", REMOTE_ADDR="203.0.113.9"), sl.short_code)
    assert limited.status_code == 429


def test_signup_anon_throttle(db, monkeypatch):
    from django.core.cache import cache
    from rest_framework.test import APIClient

    from api.throttling import AuthAnonRateThrottle

    cache.clear()
    monkeypatch.setattr(AuthAnonRateThrottle, "get_rate", lambda self: "2/min")
    # Also keep global AnonRateThrottle from interfering with this assertion.
    from rest_framework.throttling import AnonRateThrottle

    monkeypatch.setattr(AnonRateThrottle, "get_rate", lambda self: "10000/min")
    client = APIClient()
    base = {"password": "supersecret99", "accept_terms": True}
    assert client.post(
        "/api/v1/auth/signup/", {**base, "email": "t1@example.com", "organization": "T1"}, format="json"
    ).status_code == 201
    assert client.post(
        "/api/v1/auth/signup/", {**base, "email": "t2@example.com", "organization": "T2"}, format="json"
    ).status_code == 201
    blocked = client.post(
        "/api/v1/auth/signup/", {**base, "email": "t3@example.com", "organization": "T3"}, format="json"
    )
    assert blocked.status_code == 429


def test_abuse_reports_swept_by_retention(owner):
    from organizations.models import TenantContext
    from ops.tasks import cleanup_expired_artifacts
    from shortlinks.models import AbuseReport
    from shortlinks.services import create_short_link, report_abuse
    from urls.services import get_or_create_url_asset

    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://abuse-sweep.example/")
    sl = create_short_link(TenantContext(org, ws, user), asset)
    report = report_abuse(sl.short_code, reason="spam", reporter_email="reporter@example.com")
    assert report is not None
    AbuseReport.objects.filter(id=report.id).update(created_at=timezone.now() - timezone.timedelta(days=999))
    result = cleanup_expired_artifacts()
    assert result["abuse_reports"] >= 1
    assert not AbuseReport.objects.filter(id=report.id).exists()


def test_production_requires_cache_url():
    """LocMemCache must not be selectable when DJANGO_PRODUCTION=1."""
    from pathlib import Path

    settings_src = Path("harvest/settings.py").read_text(encoding="utf-8")
    assert "CACHE_URL must be set when DJANGO_PRODUCTION=1" in settings_src
    assert "LocMemCache is per-process" in settings_src


def test_remote_jwks_uri_verifies_id_token(db, rsa_idp):
    """Live JWKS path: HTTP-served JWKS + PyJWKClient (Keycloak/Okta-equivalent)."""
    payload = json.dumps(rsa_idp["jwks"]).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        org = Organization.objects.create(name="Remote", slug="remote-jwks")
        Workspace.objects.create(organization=org, name="w", slug="w")
        SSOConnection.objects.create(
            organization=org,
            email_domain="acme.io",
            default_role="analyst",
            mode=SSOConnection.Mode.OIDC_JWT,
            issuer=ISSUER,
            client_id=CLIENT_ID,
            jwks={},  # force remote fetch
            config={"jwks_uri": f"http://127.0.0.1:{port}/certs"},
        )
        user, org_out, membership = sso_login("user@acme.io", assertion=_id_token(rsa_idp))
        assert org_out == org
        assert membership.role == "analyst"
        assert user.email == "user@acme.io"
    finally:
        server.shutdown()
