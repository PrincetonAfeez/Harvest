"""Infra: feature flags, client IP, CSP / Request-ID / custom-domain middleware."""

import pytest
from django.http import HttpResponse
from django.test import RequestFactory, override_settings

from harvest.flags import all_flags, flag_enabled
from harvest.middleware import (
    ContentSecurityPolicyMiddleware,
    CustomDomainMiddleware,
    RequestIDMiddleware,
)
from harvest.netutils import client_ip


# ---------------------------------------------------------------------------
# Feature flags
# ---------------------------------------------------------------------------


@override_settings(HARVEST_FEATURE_FLAGS={"billing": True, "crawler": False, "sso": True})
def test_flag_enabled_reads_settings():
    assert flag_enabled("billing") is True
    assert flag_enabled("crawler") is False
    assert flag_enabled("sso") is True


@override_settings(HARVEST_FEATURE_FLAGS={"billing": False})
def test_flag_enabled_default_when_missing():
    assert flag_enabled("missing_flag", default=True) is True
    assert flag_enabled("missing_flag", default=False) is False
    assert flag_enabled("billing", default=True) is False


@override_settings(HARVEST_FEATURE_FLAGS={})
def test_flag_enabled_empty_flags_uses_default():
    assert flag_enabled("billing") is True
    assert flag_enabled("billing", default=False) is False


@override_settings(HARVEST_FEATURE_FLAGS={"ai_summaries": 1, "crawler": 0})
def test_flag_enabled_truthiness():
    assert flag_enabled("ai_summaries") is True
    assert flag_enabled("crawler") is False


@override_settings(HARVEST_FEATURE_FLAGS={"billing": True, "sso": False})
def test_all_flags_returns_copy():
    flags = all_flags()
    assert flags == {"billing": True, "sso": False}
    flags["billing"] = False
    assert all_flags()["billing"] is True


@override_settings()
def test_all_flags_when_attr_missing(settings):
    if hasattr(settings, "HARVEST_FEATURE_FLAGS"):
        delattr(settings, "HARVEST_FEATURE_FLAGS")
    assert all_flags() == {}


# ---------------------------------------------------------------------------
# client_ip
# ---------------------------------------------------------------------------


def _req(remote="10.0.0.1", xff=None):
    factory = RequestFactory()
    kwargs = {}
    if xff is not None:
        kwargs["HTTP_X_FORWARDED_FOR"] = xff
    request = factory.get("/", REMOTE_ADDR=remote, **kwargs)
    return request


@override_settings(HARVEST_TRUSTED_PROXY_COUNT=0)
@pytest.mark.parametrize(
    "remote,xff,expected",
    [
        ("10.0.0.1", None, "10.0.0.1"),
        ("10.0.0.1", "1.2.3.4", "10.0.0.1"),
        ("10.0.0.1", "1.2.3.4, 5.6.7.8", "10.0.0.1"),
        ("", None, ""),
        ("", "9.9.9.9", ""),
    ],
)
def test_client_ip_ignores_xff_when_untrusted(remote, xff, expected):
    assert client_ip(_req(remote, xff)) == expected


@override_settings(HARVEST_TRUSTED_PROXY_COUNT=1)
@pytest.mark.parametrize(
    "remote,xff,expected",
    [
        ("10.0.0.1", None, "10.0.0.1"),
        ("10.0.0.1", "", "10.0.0.1"),
        ("10.0.0.1", "1.2.3.4", "1.2.3.4"),
        # index = len(chain) - hops → rightmost trusted hop
        ("10.0.0.1", "1.2.3.4, 5.6.7.8", "5.6.7.8"),
        ("10.0.0.1", "1.2.3.4, 5.6.7.8, 9.9.9.9", "9.9.9.9"),
        ("10.0.0.1", "  8.8.8.8  ", "8.8.8.8"),
        ("10.0.0.1", " , , ", "10.0.0.1"),
    ],
)
def test_client_ip_trusts_one_proxy_hop(remote, xff, expected):
    assert client_ip(_req(remote, xff)) == expected


@override_settings(HARVEST_TRUSTED_PROXY_COUNT=2)
def test_client_ip_trusts_two_proxy_hops():
    # index = 3 - 2 → chain[1]
    assert client_ip(_req("10.0.0.1", "1.1.1.1, 2.2.2.2, 3.3.3.3")) == "2.2.2.2"


@override_settings(HARVEST_TRUSTED_PROXY_COUNT=5)
def test_client_ip_clamps_when_fewer_hops_than_trusted():
    assert client_ip(_req("10.0.0.1", "9.9.9.9")) == "9.9.9.9"


# ---------------------------------------------------------------------------
# ContentSecurityPolicyMiddleware
# ---------------------------------------------------------------------------


def test_csp_middleware_sets_csp_and_referrer():
    def view(request):
        return HttpResponse("ok")

    mw = ContentSecurityPolicyMiddleware(view)
    response = mw(RequestFactory().get("/"))
    assert response["Content-Security-Policy"] == ContentSecurityPolicyMiddleware.DEFAULT_POLICY
    assert response["Referrer-Policy"] == "strict-origin-when-cross-origin"


@override_settings(HARVEST_CSP_POLICY="default-src 'none'")
def test_csp_middleware_uses_settings_override():
    mw = ContentSecurityPolicyMiddleware(lambda r: HttpResponse("ok"))
    response = mw(RequestFactory().get("/"))
    assert response["Content-Security-Policy"] == "default-src 'none'"


def test_csp_middleware_does_not_overwrite_existing_headers():
    def view(request):
        resp = HttpResponse("ok")
        resp["Content-Security-Policy"] = "custom"
        resp["Referrer-Policy"] = "no-referrer"
        return resp

    response = ContentSecurityPolicyMiddleware(view)(RequestFactory().get("/"))
    assert response["Content-Security-Policy"] == "custom"
    assert response["Referrer-Policy"] == "no-referrer"


# ---------------------------------------------------------------------------
# RequestIDMiddleware
# ---------------------------------------------------------------------------


def test_request_id_middleware_generates_when_absent():
    mw = RequestIDMiddleware(lambda r: HttpResponse("ok"))
    request = RequestFactory().get("/")
    response = mw(request)
    assert getattr(request, "request_id")
    assert len(request.request_id) == 32
    assert response["X-Request-ID"] == request.request_id


def test_request_id_middleware_echoes_incoming():
    mw = RequestIDMiddleware(lambda r: HttpResponse("ok"))
    request = RequestFactory().get("/", HTTP_X_REQUEST_ID="abc-trace-123")
    response = mw(request)
    assert request.request_id == "abc-trace-123"
    assert response["X-Request-ID"] == "abc-trace-123"


def test_request_id_middleware_generates_unique_ids():
    mw = RequestIDMiddleware(lambda r: HttpResponse("ok"))
    a = mw(RequestFactory().get("/"))
    b = mw(RequestFactory().get("/"))
    assert a["X-Request-ID"] != b["X-Request-ID"]


# ---------------------------------------------------------------------------
# CustomDomainMiddleware
# ---------------------------------------------------------------------------


@override_settings(ALLOWED_HOSTS=["*"])
def test_custom_domain_middleware_sets_urlconf(monkeypatch):
    sentinel = object()

    def fake_domain_for_host(host):
        assert host == "go.acme.com"
        return sentinel

    monkeypatch.setattr("customdomains.services.domain_for_host", fake_domain_for_host)
    request = RequestFactory().get("/", HTTP_HOST="go.acme.com")
    CustomDomainMiddleware(lambda r: HttpResponse("ok"))(request)
    assert request.urlconf == "customdomains.urls"


@override_settings(ALLOWED_HOSTS=["*"])
def test_custom_domain_middleware_skips_default_hosts(monkeypatch):
    called = {"n": 0}

    def boom(host):
        called["n"] += 1
        raise AssertionError("should not look up default hosts")

    monkeypatch.setattr("customdomains.services.domain_for_host", boom)
    for host in ("localhost", "127.0.0.1", "testserver", "web"):
        request = RequestFactory().get("/", HTTP_HOST=host)
        CustomDomainMiddleware(lambda r: HttpResponse("ok"))(request)
        assert not hasattr(request, "urlconf") or request.urlconf != "customdomains.urls"
    assert called["n"] == 0


@override_settings(ALLOWED_HOSTS=["*"])
def test_custom_domain_middleware_no_urlconf_when_domain_missing(monkeypatch):
    monkeypatch.setattr("customdomains.services.domain_for_host", lambda host: None)
    request = RequestFactory().get("/", HTTP_HOST="unknown.example")
    CustomDomainMiddleware(lambda r: HttpResponse("ok"))(request)
    assert getattr(request, "urlconf", None) is None


@override_settings(ALLOWED_HOSTS=["*"])
def test_custom_domain_middleware_swallows_lookup_errors(monkeypatch):
    def boom(host):
        raise RuntimeError("db down")

    monkeypatch.setattr("customdomains.services.domain_for_host", boom)
    request = RequestFactory().get("/", HTTP_HOST="go.acme.com")
    response = CustomDomainMiddleware(lambda r: HttpResponse("ok"))(request)
    assert response.status_code == 200
    assert getattr(request, "urlconf", None) is None


@override_settings(ALLOWED_HOSTS=["*"])
def test_custom_domain_middleware_strips_port(monkeypatch):
    seen = []

    monkeypatch.setattr(
        "customdomains.services.domain_for_host",
        lambda host: seen.append(host) or object(),
    )
    request = RequestFactory().get("/", HTTP_HOST="go.acme.com:8443")
    CustomDomainMiddleware(lambda r: HttpResponse("ok"))(request)
    assert seen == ["go.acme.com"]
    assert request.urlconf == "customdomains.urls"
