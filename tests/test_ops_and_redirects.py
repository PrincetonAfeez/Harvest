"""Ops health endpoints and redirect hop risk-flag helpers."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.test import Client

from fetching.fetcher import FetchNetworkError, FetchPolicyError
from organizations.models import TenantContext
from redirects.models import RedirectHop, RedirectTrace
from redirects.services import EXCESSIVE_HOP_THRESHOLD, TRACKING_PARAMS, _hop_risk_flags, run_redirect_trace
from urls.services import get_or_create_url_asset


# ---------- ops ----------


@pytest.mark.django_db
def test_healthz_ok():
    client = Client()
    resp = client.get("/ops/healthz/")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "version" in data


@pytest.mark.django_db
def test_readyz_reports_checks():
    client = Client()
    resp = client.get("/ops/readyz/")
    assert resp.status_code in (200, 503)
    data = resp.json()
    assert data["status"] in ("ready", "not-ready")
    assert "database" in data["checks"]
    assert "cache" in data["checks"]


@pytest.mark.django_db
def test_readyz_ready_when_deps_ok():
    client = Client()
    resp = client.get("/ops/readyz/")
    data = resp.json()
    if resp.status_code == 200:
        assert data["status"] == "ready"
        assert data["checks"]["database"] == "ok"
        assert data["checks"]["cache"] == "ok"


@pytest.mark.django_db
def test_healthz_version_from_env(monkeypatch):
    monkeypatch.setenv("APP_VERSION", "1.2.3-test")
    client = Client()
    assert client.get("/ops/healthz/").json()["version"] == "1.2.3-test"


# ---------- redirect risk flags ----------


def test_hop_risk_https_downgrade():
    flags = _hop_risk_flags("https://a.example/x", "http://a.example/y")
    assert "https_downgrade" in flags


def test_hop_risk_https_upgrade():
    flags = _hop_risk_flags("http://a.example/x", "https://a.example/y")
    assert "https_upgrade" in flags


def test_hop_risk_cross_domain():
    flags = _hop_risk_flags("https://a.example/x", "https://b.example/y")
    assert "cross_domain" in flags


def test_hop_risk_tracking_params():
    for param in sorted(TRACKING_PARAMS)[:3]:
        flags = _hop_risk_flags("https://a.example/", f"https://a.example/?{param}=1")
        assert "tracking_params" in flags


def test_hop_risk_same_domain_clean():
    flags = _hop_risk_flags("https://a.example/x", "https://a.example/y")
    assert flags == []


def test_hop_risk_combines_flags():
    flags = _hop_risk_flags(
        "https://a.example/",
        "http://other.example/?utm_source=nl",
    )
    assert "https_downgrade" in flags
    assert "cross_domain" in flags
    assert "tracking_params" in flags


# ---------- run_redirect_trace ----------


@pytest.mark.django_db
def test_run_redirect_trace_records_hops(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://redir.example/start")

    chain = [
        {
            "source_url": "https://redir.example/start",
            "target_url": "https://other.example/land?utm_source=x",
            "status_code": 302,
            "location": "https://other.example/land?utm_source=x",
        }
    ]
    result = SimpleNamespace(
        redirect_chain=chain,
        final_url="https://other.example/land?utm_source=x",
        timing={"total": 0.12},
    )
    mock_fetcher = MagicMock()
    mock_fetcher.fetch.return_value = result
    monkeypatch.setattr("redirects.services.Fetcher", lambda: mock_fetcher)

    ctx = TenantContext(org, ws, user)
    trace = run_redirect_trace(ctx, asset)
    assert trace.status == RedirectTrace.Status.COMPLETED
    assert trace.hop_count == 1
    hop = RedirectHop.objects.get(trace=trace)
    assert "cross_domain" in hop.risk_flags
    assert "tracking_params" in hop.risk_flags


@pytest.mark.django_db
def test_run_redirect_trace_policy_block(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://redir.example/block")
    mock_fetcher = MagicMock()
    mock_fetcher.fetch.side_effect = FetchPolicyError("blocked by policy")
    monkeypatch.setattr("redirects.services.Fetcher", lambda: mock_fetcher)

    trace = run_redirect_trace(TenantContext(org, ws, user), asset)
    assert trace.status == RedirectTrace.Status.BLOCKED
    assert trace.hop_count == 0


@pytest.mark.django_db
def test_run_redirect_trace_hop_limit_as_loop(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://redir.example/loop")
    mock_fetcher = MagicMock()
    mock_fetcher.fetch.side_effect = FetchPolicyError("hop limit exceeded")
    monkeypatch.setattr("redirects.services.Fetcher", lambda: mock_fetcher)

    trace = run_redirect_trace(TenantContext(org, ws, user), asset)
    assert trace.status == RedirectTrace.Status.LOOP


@pytest.mark.django_db
def test_run_redirect_trace_timeout(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://redir.example/to")
    err = FetchNetworkError("timed out", category="timeout")
    mock_fetcher = MagicMock()
    mock_fetcher.fetch.side_effect = err
    monkeypatch.setattr("redirects.services.Fetcher", lambda: mock_fetcher)

    trace = run_redirect_trace(TenantContext(org, ws, user), asset)
    assert trace.status == RedirectTrace.Status.TIMEOUT


@pytest.mark.django_db
def test_run_redirect_trace_network_failed(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://redir.example/net")
    err = FetchNetworkError("connection reset", category="network")
    mock_fetcher = MagicMock()
    mock_fetcher.fetch.side_effect = err
    monkeypatch.setattr("redirects.services.Fetcher", lambda: mock_fetcher)

    trace = run_redirect_trace(TenantContext(org, ws, user), asset)
    assert trace.status == RedirectTrace.Status.FAILED


@pytest.mark.django_db
def test_run_redirect_trace_detects_loop_in_chain(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://redir.example/cycle")
    start = asset.normalized_url
    chain = [
        {
            "source_url": start,
            "target_url": "https://redir.example/b",
            "status_code": 302,
            "location": "https://redir.example/b",
        },
        {
            "source_url": "https://redir.example/b",
            "target_url": start,
            "status_code": 302,
            "location": start,
        },
    ]
    result = SimpleNamespace(redirect_chain=chain, final_url=start, timing={"total": 0.2})
    mock_fetcher = MagicMock()
    mock_fetcher.fetch.return_value = result
    monkeypatch.setattr("redirects.services.Fetcher", lambda: mock_fetcher)

    trace = run_redirect_trace(TenantContext(org, ws, user), asset)
    assert trace.status == RedirectTrace.Status.LOOP


@pytest.mark.django_db
def test_excessive_hops_flag(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://redir.example/many")
    start = asset.normalized_url
    chain = []
    prev = start
    for i in range(EXCESSIVE_HOP_THRESHOLD + 2):
        target = f"https://redir.example/h{i}"
        chain.append(
            {
                "source_url": prev,
                "target_url": target,
                "status_code": 302,
                "location": target,
            }
        )
        prev = target
    result = SimpleNamespace(redirect_chain=chain, final_url=prev, timing={"total": 1.0})
    mock_fetcher = MagicMock()
    mock_fetcher.fetch.return_value = result
    monkeypatch.setattr("redirects.services.Fetcher", lambda: mock_fetcher)

    trace = run_redirect_trace(TenantContext(org, ws, user), asset)
    hops = list(RedirectHop.objects.filter(trace=trace))
    assert hops
    assert all("excessive_hops" in h.risk_flags for h in hops)
