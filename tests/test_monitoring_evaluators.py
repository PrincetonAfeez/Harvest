"""Monitor evaluators: TCP / DNS / SSL, dispatch, claim, reap, rollup."""

import ssl
import time
from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from fetching.fetcher import FetchNetworkError, FetchPolicyError
from monitoring.models import HealthMonitor, MonitorCheck, MonitorUptimeDay
from monitoring.services import (
    _eval_dns,
    _eval_ssl_cert,
    _eval_tcp,
    _resolve_or_fail,
    claim_due_monitors,
    evaluate_monitor,
    reap_stuck_monitors,
    rollup_uptime,
)
from organizations.models import TenantContext
from urls.services import get_or_create_url_asset


def _ctx(tenant):
    user, org, ws = tenant
    return TenantContext(org, ws, user)


def _monitor(tenant, url="https://example.com/", **kwargs):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(_ctx(tenant), url)
    defaults = {
        "organization": org,
        "workspace": ws,
        "url_asset": asset,
        "name": "m",
        "next_check_at": timezone.now(),
    }
    defaults.update(kwargs)
    return HealthMonitor.objects.create(**defaults)


class _CM:
    """Minimal context-manager socket / SSL socket stand-in."""

    def __init__(self, cert=None, raise_on_enter=None):
        self._cert = cert or {}
        self._raise = raise_on_enter

    def __enter__(self):
        if self._raise:
            raise self._raise
        return self

    def __exit__(self, *a):
        return False

    def getpeercert(self):
        return self._cert

    def wrap_socket(self, sock, server_hostname=None):
        return self


# ---------------------------------------------------------------------------
# _resolve_or_fail
# ---------------------------------------------------------------------------


def test_resolve_or_fail_success(monkeypatch):
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda host, port: ("1.2.3.4", "5.6.7.8"),
    )
    pinned, err = _resolve_or_fail("example.com", 443)
    assert pinned == "1.2.3.4"
    assert err is None


def test_resolve_or_fail_policy_block(monkeypatch):
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: (_ for _ in ()).throw(FetchPolicyError("blocked")),
    )
    pinned, err = _resolve_or_fail("evil.local", 80)
    assert pinned is None
    assert err == (MonitorCheck.Result.BLOCKED, "harvest", "policy_block")


def test_resolve_or_fail_dns_error(monkeypatch):
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: (_ for _ in ()).throw(FetchNetworkError("nxdomain")),
    )
    pinned, err = _resolve_or_fail("nope.invalid", 80)
    assert pinned is None
    assert err == (MonitorCheck.Result.DNS_ERROR, "target", "dns")


# ---------------------------------------------------------------------------
# TCP
# ---------------------------------------------------------------------------


def test_eval_tcp_up(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.TCP, target_port=443)
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: ("1.2.3.4",),
    )
    monkeypatch.setattr(
        "monitoring.services.socket.create_connection",
        lambda *a, **k: _CM(),
    )
    result, attribution, code, fail, dur = _eval_tcp(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.UP
    assert attribution == "target"
    assert code is None
    assert fail == ""
    assert dur >= 0


def test_eval_tcp_down_connect_failed(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.TCP, target_port=22)
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: ("1.2.3.4",),
    )
    monkeypatch.setattr(
        "monitoring.services.socket.create_connection",
        lambda *a, **k: (_ for _ in ()).throw(OSError("refused")),
    )
    result, attribution, code, fail, dur = _eval_tcp(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.DOWN
    assert fail == "connect_failed"
    assert attribution == "target"


def test_eval_tcp_policy_block(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.TCP, target_port=80)
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: (_ for _ in ()).throw(FetchPolicyError("ssrf")),
    )
    result, attribution, code, fail, dur = _eval_tcp(mon, _ctx(tenant))
    assert (result, attribution, fail) == (MonitorCheck.Result.BLOCKED, "harvest", "policy_block")
    assert dur == 0


# ---------------------------------------------------------------------------
# DNS
# ---------------------------------------------------------------------------


def test_eval_dns_up(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.DNS, expected_dns_value="1.2.3.4")
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: ("1.2.3.4", "5.6.7.8"),
    )
    result, attribution, code, fail, dur = _eval_dns(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.UP
    assert fail == ""
    assert attribution == "target"


def test_eval_dns_up_without_expected_value(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.DNS, expected_dns_value="")
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: ("9.9.9.9",),
    )
    result, *_ = _eval_dns(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.UP


def test_eval_dns_mismatch(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.DNS, expected_dns_value="8.8.8.8")
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: ("1.2.3.4",),
    )
    result, attribution, code, fail, dur = _eval_dns(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.DOWN
    assert fail == "dns_mismatch"


def test_eval_dns_policy_block(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.DNS)
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: (_ for _ in ()).throw(FetchPolicyError("blocked")),
    )
    result, attribution, code, fail, dur = _eval_dns(mon, _ctx(tenant))
    assert (result, attribution, fail, dur) == (
        MonitorCheck.Result.BLOCKED,
        "harvest",
        "policy_block",
        0,
    )


def test_eval_dns_network_error(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.DNS)
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: (_ for _ in ()).throw(FetchNetworkError("nxdomain")),
    )
    result, attribution, code, fail, dur = _eval_dns(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.DNS_ERROR
    assert fail == "dns"
    assert attribution == "target"


# ---------------------------------------------------------------------------
# SSL cert
# ---------------------------------------------------------------------------


def _patch_ssl_happy(monkeypatch, days_left=90):
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: ("1.2.3.4",),
    )
    sock = _CM(cert={"notAfter": "unused"})
    monkeypatch.setattr(
        "monitoring.services.socket.create_connection",
        lambda *a, **k: sock,
    )
    ctx = MagicMock()
    ctx.wrap_socket.return_value = sock
    monkeypatch.setattr("monitoring.services.ssl.create_default_context", lambda: ctx)
    monkeypatch.setattr(
        "monitoring.services.ssl.cert_time_to_seconds",
        lambda s: time.time() + days_left * 86400,
    )


def test_eval_ssl_up(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.SSL_CERT, cert_expiry_warn_days=14)
    _patch_ssl_happy(monkeypatch, days_left=90)
    result, attribution, code, fail, dur = _eval_ssl_cert(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.UP
    assert fail == ""


def test_eval_ssl_expiring(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.SSL_CERT, cert_expiry_warn_days=14)
    _patch_ssl_happy(monkeypatch, days_left=7)
    result, attribution, code, fail, dur = _eval_ssl_cert(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.DEGRADED
    assert fail == "cert_expiring"


def test_eval_ssl_expired(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.SSL_CERT)
    _patch_ssl_happy(monkeypatch, days_left=-1)
    result, attribution, code, fail, dur = _eval_ssl_cert(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.DOWN
    assert fail == "cert_expired"


def test_eval_ssl_tls_error(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.SSL_CERT)
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: ("1.2.3.4",),
    )
    monkeypatch.setattr(
        "monitoring.services.socket.create_connection",
        lambda *a, **k: _CM(),
    )
    bad_ctx = MagicMock()
    bad_ctx.wrap_socket.side_effect = ssl.SSLError("handshake failed")
    monkeypatch.setattr("monitoring.services.ssl.create_default_context", lambda: bad_ctx)
    result, attribution, code, fail, dur = _eval_ssl_cert(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.TLS_ERROR
    assert fail == "tls_error"


def test_eval_ssl_network_down(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.SSL_CERT)
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: ("1.2.3.4",),
    )
    monkeypatch.setattr(
        "monitoring.services.socket.create_connection",
        lambda *a, **k: (_ for _ in ()).throw(TimeoutError("timeout")),
    )
    result, attribution, code, fail, dur = _eval_ssl_cert(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.DOWN
    assert fail == "network"


def test_eval_ssl_resolve_failure(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.SSL_CERT)
    monkeypatch.setattr(
        "monitoring.services.resolve_and_validate",
        lambda h, p: (_ for _ in ()).throw(FetchNetworkError("dns")),
    )
    result, attribution, code, fail, dur = _eval_ssl_cert(mon, _ctx(tenant))
    assert result == MonitorCheck.Result.DNS_ERROR
    assert fail == "dns"


# ---------------------------------------------------------------------------
# evaluate_monitor dispatch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "monitor_type",
    [
        HealthMonitor.Type.TCP,
        HealthMonitor.Type.DNS,
        HealthMonitor.Type.SSL_CERT,
        HealthMonitor.Type.HTTP,
        HealthMonitor.Type.KEYWORD,
    ],
)
def test_evaluate_monitor_dispatches(monkeypatch, tenant, monitor_type):
    import monitoring.services as ms

    mon = _monitor(tenant, monitor_type=monitor_type)
    expected = (MonitorCheck.Result.UP, "target", 200, "", 12)
    # _EVALUATORS holds function refs from import time — patch the dict entry.
    monkeypatch.setitem(ms._EVALUATORS, monitor_type, lambda m, c: expected)
    assert evaluate_monitor(mon, _ctx(tenant)) == expected


def test_evaluate_monitor_unknown_type_falls_back_to_http(monkeypatch, tenant):
    mon = _monitor(tenant, monitor_type=HealthMonitor.Type.HTTP)
    mon.monitor_type = "unknown_type"
    called = {}

    def fake_http(m, c):
        called["ok"] = True
        return MonitorCheck.Result.UP, "target", 200, "", 1

    monkeypatch.setattr("monitoring.services._eval_http", fake_http)
    result = evaluate_monitor(mon, _ctx(tenant))
    assert called["ok"]
    assert result[0] == MonitorCheck.Result.UP


# ---------------------------------------------------------------------------
# claim / reap / rollup
# ---------------------------------------------------------------------------


def test_claim_due_monitors_returns_due(tenant):
    past = timezone.now() - timezone.timedelta(minutes=5)
    due = _monitor(tenant, next_check_at=past, status=HealthMonitor.Status.ACTIVE, in_progress=False)
    future = _monitor(
        tenant,
        url="https://future.example/",
        next_check_at=timezone.now() + timezone.timedelta(hours=1),
    )
    paused = _monitor(
        tenant,
        url="https://paused.example/",
        next_check_at=past,
        status=HealthMonitor.Status.PAUSED,
    )
    claimed = claim_due_monitors(limit=50)
    ids = [c[0] for c in claimed]
    assert due.id in ids
    assert future.id not in ids
    assert paused.id not in ids
    due.refresh_from_db()
    assert due.in_progress is True
    assert due.in_progress_since is not None
    assert due.next_check_at > timezone.now()


def test_claim_due_monitors_skips_in_progress(tenant):
    past = timezone.now() - timezone.timedelta(minutes=5)
    _monitor(
        tenant,
        next_check_at=past,
        in_progress=True,
        in_progress_since=timezone.now(),
    )
    assert claim_due_monitors() == []


def test_reap_stuck_monitors(tenant):
    stuck = _monitor(
        tenant,
        in_progress=True,
        in_progress_since=timezone.now() - timezone.timedelta(hours=2),
    )
    fresh = _monitor(
        tenant,
        url="https://fresh.example/",
        in_progress=True,
        in_progress_since=timezone.now(),
    )
    n = reap_stuck_monitors(max_seconds=900)
    assert n == 1
    stuck.refresh_from_db()
    fresh.refresh_from_db()
    assert stuck.in_progress is False
    assert stuck.in_progress_since is None
    assert fresh.in_progress is True


def test_rollup_uptime(tenant):
    user, org, ws = tenant
    mon = _monitor(tenant)
    now = timezone.now()
    for i, result in enumerate(
        [
            MonitorCheck.Result.UP,
            MonitorCheck.Result.UP,
            MonitorCheck.Result.DOWN,
            MonitorCheck.Result.DEGRADED,
        ]
    ):
        MonitorCheck.objects.create(
            organization=org,
            workspace=ws,
            monitor=mon,
            scheduled_time=now.replace(microsecond=0) - timezone.timedelta(seconds=i),
            result=result,
            duration_ms=100 + i,
        )
    written = rollup_uptime(days_back=1)
    assert written >= 1
    day = MonitorUptimeDay.objects.get(monitor=mon, day=now.date())
    assert day.total_checks == 4
    assert day.up_checks == 2
    assert day.degraded_checks == 1
    assert day.down_checks == 1
    assert day.uptime_pct == 75.0
