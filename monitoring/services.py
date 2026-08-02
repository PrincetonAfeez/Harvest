"""Domain services for monitoring."""

import random
import socket
import ssl
import time
from datetime import timedelta
from urllib.parse import urlsplit

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from audit.services import emit_event
from fetching.fetcher import FetchNetworkError, FetchPolicy, FetchPolicyError, resolve_and_validate
from fetching.models import FetchSnapshot
from fetching.services import fetch_url_asset
from organizations.models import TenantContext

from .models import HealthMonitor, Incident, MonitorCheck

# Fetch failure category -> (MonitorCheck.Result, attribution)
_FAILURE_MAP = {
    FetchSnapshot.FailureCategory.POLICY_BLOCK: (MonitorCheck.Result.BLOCKED, "harvest"),
    FetchSnapshot.FailureCategory.DNS: (MonitorCheck.Result.DNS_ERROR, "target"),
    FetchSnapshot.FailureCategory.TIMEOUT: (MonitorCheck.Result.TIMEOUT, "target"),
    FetchSnapshot.FailureCategory.NETWORK: (MonitorCheck.Result.DOWN, "target"),
}
# Results that count as a target-side outage for incident purposes.
_OUTAGE_RESULTS = {
    MonitorCheck.Result.DOWN,
    MonitorCheck.Result.TIMEOUT,
    MonitorCheck.Result.DNS_ERROR,
    MonitorCheck.Result.TLS_ERROR,
}


def claim_due_monitors(limit: int = 100) -> list[tuple[int, str]]:
    now = timezone.now()
    claimed: list[tuple[int, str]] = []
    with transaction.atomic():
        monitors = (
            HealthMonitor.objects.select_for_update(skip_locked=True)
            .filter(status=HealthMonitor.Status.ACTIVE, next_check_at__lte=now, in_progress=False)
            .order_by("organization_id", "next_check_at")[:limit]
        )
        for monitor in monitors:
            scheduled_time = monitor.next_check_at
            jitter = random.randint(0, max(5, monitor.check_interval_seconds // 20))
            # Fire-once catch-up: always advance from *now*, never stack backlog.
            monitor.next_check_at = now + timedelta(seconds=monitor.check_interval_seconds + jitter)
            monitor.in_progress = True
            monitor.in_progress_since = now
            monitor.save(update_fields=["next_check_at", "in_progress", "in_progress_since", "updated_at"])
            claimed.append((monitor.id, scheduled_time.isoformat()))
    return claimed


def _classify(monitor: HealthMonitor, fetch: FetchSnapshot) -> tuple[str, str]:
    """Return (result, attribution)."""
    if fetch.failure_category:
        return _FAILURE_MAP.get(fetch.failure_category, (MonitorCheck.Result.DOWN, "target"))
    code = fetch.status_code or 0
    if monitor.expected_status_min <= code <= monitor.expected_status_max:
        duration_ms = int(fetch.timing.get("total", 0) * 1000)
        if duration_ms > monitor.degraded_latency_ms:
            return (MonitorCheck.Result.DEGRADED, "target")
        return (MonitorCheck.Result.UP, "target")
    return (MonitorCheck.Result.DOWN, "target")


R = MonitorCheck.Result


def _host_port(monitor, default_port):
    parts = urlsplit(monitor.url_asset.normalized_url)
    return parts.hostname, (monitor.target_port or parts.port or default_port)


def _fetch_policy(monitor, fetch_body):
    return FetchPolicy(
        fetch_body=fetch_body,
        connect_timeout=min(5.0, monitor.timeout_seconds),
        read_timeout=monitor.timeout_seconds,
        total_timeout=monitor.timeout_seconds * 2,
    )


def _eval_http(monitor, ctx):
    fetch = fetch_url_asset(ctx, monitor.url_asset, _fetch_policy(monitor, monitor.method == HealthMonitor.Method.GET))
    result, attribution = _classify(monitor, fetch)
    return result, attribution, fetch.status_code, fetch.failure_category, int(fetch.timing.get("total", 0) * 1000)


def _eval_keyword(monitor, ctx):
    fetch = fetch_url_asset(ctx, monitor.url_asset, _fetch_policy(monitor, True))
    dur = int(fetch.timing.get("total", 0) * 1000)
    if fetch.failure_category:
        result, attribution = _classify(monitor, fetch)
        return result, attribution, fetch.status_code, fetch.failure_category, dur
    body = getattr(fetch, "fetched_body", b"")
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else (body or "")
    present = monitor.keyword.lower() in text.lower()
    ok = present == monitor.keyword_should_be_present
    return (R.UP if ok else R.DOWN), "target", fetch.status_code, ("" if ok else "keyword_mismatch"), dur


def _resolve_or_fail(host, port):
    """Returns (pinned_ip, None) or (None, (result, attribution, failure_category))."""
    try:
        return resolve_and_validate(host, port)[0], None
    except FetchPolicyError:
        return None, (R.BLOCKED, "harvest", "policy_block")
    except FetchNetworkError:
        return None, (R.DNS_ERROR, "target", "dns")


def _eval_ssl_cert(monitor, ctx):
    host, port = _host_port(monitor, 443)
    started = time.monotonic()
    pinned, err = _resolve_or_fail(host, port)
    if err:
        return err[0], err[1], None, err[2], 0
    try:
        context = ssl.create_default_context()
        with socket.create_connection((pinned, port), monitor.timeout_seconds) as sock:
            with context.wrap_socket(sock, server_hostname=host) as ssock:
                cert = ssock.getpeercert()
    except ssl.SSLError:
        return R.TLS_ERROR, "target", None, "tls_error", int((time.monotonic() - started) * 1000)
    except (OSError, TimeoutError):
        return R.DOWN, "target", None, "network", int((time.monotonic() - started) * 1000)
    dur = int((time.monotonic() - started) * 1000)
    days_left = (ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) / 86400
    if days_left <= 0:
        return R.DOWN, "target", None, "cert_expired", dur
    if days_left <= monitor.cert_expiry_warn_days:
        return R.DEGRADED, "target", None, "cert_expiring", dur
    return R.UP, "target", None, "", dur


def _eval_tcp(monitor, ctx):
    host, port = _host_port(monitor, monitor.target_port or 80)
    started = time.monotonic()
    pinned, err = _resolve_or_fail(host, port)
    if err:
        return err[0], err[1], None, err[2], 0
    try:
        with socket.create_connection((pinned, port), monitor.timeout_seconds):
            pass
    except (OSError, TimeoutError):
        return R.DOWN, "target", None, "connect_failed", int((time.monotonic() - started) * 1000)
    return R.UP, "target", None, "", int((time.monotonic() - started) * 1000)


def _eval_dns(monitor, ctx):
    host, _ = _host_port(monitor, 0)
    started = time.monotonic()
    try:
        resolved = resolve_and_validate(host, 80)
    except FetchPolicyError:
        return R.BLOCKED, "harvest", None, "policy_block", 0
    except FetchNetworkError:
        return R.DNS_ERROR, "target", None, "dns", int((time.monotonic() - started) * 1000)
    dur = int((time.monotonic() - started) * 1000)
    if monitor.expected_dns_value and monitor.expected_dns_value not in resolved:
        return R.DOWN, "target", None, "dns_mismatch", dur
    return R.UP, "target", None, "", dur


_EVALUATORS = {
    HealthMonitor.Type.HTTP: _eval_http,
    HealthMonitor.Type.KEYWORD: _eval_keyword,
    HealthMonitor.Type.SSL_CERT: _eval_ssl_cert,
    HealthMonitor.Type.TCP: _eval_tcp,
    HealthMonitor.Type.DNS: _eval_dns,
}


def evaluate_monitor(monitor, ctx):
    """Dispatch to the check evaluator for this monitor's type.

    Returns (result, attribution, status_code, failure_category, duration_ms).
    """
    return _EVALUATORS.get(monitor.monitor_type, _eval_http)(monitor, ctx)


def run_monitor_check(monitor_id: int, scheduled_time_iso: str) -> MonitorCheck:
    monitor = HealthMonitor.objects.select_related("organization", "workspace", "url_asset").get(id=monitor_id)
    scheduled_time = parse_datetime(scheduled_time_iso) or timezone.now()
    ctx = TenantContext(monitor.organization, monitor.workspace)
    try:
        result, attribution, status_code, failure_category, duration_ms = evaluate_monitor(monitor, ctx)
        try:
            check, created = MonitorCheck.objects.get_or_create(
                monitor=monitor,
                scheduled_time=scheduled_time,
                defaults={
                    "organization": monitor.organization,
                    "workspace": monitor.workspace,
                    "result": result,
                    "status_code": status_code,
                    "failure_category": failure_category,
                    "failure_attribution": attribution,
                    "duration_ms": duration_ms,
                },
            )
        except IntegrityError:
            check = MonitorCheck.objects.get(monitor=monitor, scheduled_time=scheduled_time)
            created = False

        if created:
            _apply_incident_lifecycle(monitor, check)
            monitor.last_status_code = check.status_code
            monitor.last_failure_category = check.failure_category
    finally:
        # No-overlap guard: always release the in-flight marker, even on error.
        HealthMonitor.objects.filter(id=monitor.id).update(
            in_progress=False,
            in_progress_since=None,
            last_status_code=monitor.last_status_code,
            last_failure_category=monitor.last_failure_category,
            consecutive_failures=monitor.consecutive_failures,
            consecutive_successes=monitor.consecutive_successes,
        )
    return check


def _apply_incident_lifecycle(monitor: HealthMonitor, check: MonitorCheck) -> None:
    is_up = check.result in {MonitorCheck.Result.UP, MonitorCheck.Result.DEGRADED}
    is_target_outage = check.result in _OUTAGE_RESULTS and check.failure_attribution == "target"

    if not is_up and not is_target_outage:
        # Our-side/blocked results don't move the incident state machine.
        return

    from django.db import transaction

    with transaction.atomic():
        # Lock first, then increment counters under the lock (avoids lost updates / duplicate OPEN).
        locked = HealthMonitor.objects.select_for_update().get(pk=monitor.pk)
        if is_up:
            locked.consecutive_successes += 1
            locked.consecutive_failures = 0
        else:
            locked.consecutive_failures += 1
            locked.consecutive_successes = 0
        locked.save(
            update_fields=["consecutive_successes", "consecutive_failures", "updated_at"]
        )
        monitor.consecutive_successes = locked.consecutive_successes
        monitor.consecutive_failures = locked.consecutive_failures

        open_incident = (
            Incident.objects.select_for_update()
            .filter(monitor=locked, status__in=[Incident.Status.OPEN, Incident.Status.ACKNOWLEDGED])
            .first()
        )

        if is_up:
            if open_incident and locked.consecutive_successes >= locked.recovery_threshold:
                open_incident.status = Incident.Status.RESOLVED
                open_incident.resolved_by_check = check
                open_incident.resolved_at = timezone.now()
                open_incident.save(update_fields=["status", "resolved_by_check", "resolved_at", "updated_at"])
                emit_event(locked.organization, "IncidentResolved", "Incident", open_incident.id,
                           {"monitor": locked.id}, locked.workspace)
                emit_event(locked.organization, "HealthStateChanged", "HealthMonitor", locked.id,
                           {"state": "up"}, locked.workspace)
            return

        if not open_incident and locked.consecutive_failures >= locked.failure_threshold:
            incident = Incident.objects.create(
                organization=locked.organization,
                workspace=locked.workspace,
                monitor=locked,
                opened_by_check=check,
                title=f"{locked.name} is {check.result}",
            )
            emit_event(locked.organization, "IncidentOpened", "Incident", incident.id,
                       {"monitor": locked.id, "result": check.result}, locked.workspace)
            emit_event(locked.organization, "HealthStateChanged", "HealthMonitor", locked.id,
                       {"state": "down"}, locked.workspace)


def rollup_uptime(days_back: int = 3) -> int:
    """Aggregate MonitorCheck into MonitorUptimeDay so uptime history survives the
    retention sweep that deletes raw checks. Idempotent: recomputes each day in the
    trailing window."""
    from django.db.models import Avg, Count, Max, Q

    from .models import MonitorUptimeDay

    today = timezone.now().date()
    written = 0
    for offset in range(days_back):
        day = today - timedelta(days=offset)
        rows = (
            MonitorCheck.objects.filter(scheduled_time__date=day)
            .values("monitor_id", "organization_id")
            .annotate(
                total=Count("id"),
                up=Count("id", filter=Q(result=MonitorCheck.Result.UP)),
                degraded=Count("id", filter=Q(result=MonitorCheck.Result.DEGRADED)),
                down=Count("id", filter=~Q(result__in=[MonitorCheck.Result.UP, MonitorCheck.Result.DEGRADED])),
                avg_ms=Avg("duration_ms"),
                max_ms=Max("duration_ms"),
            )
        )
        for row in rows:
            total = row["total"] or 0
            healthy = (row["up"] or 0) + (row["degraded"] or 0)
            MonitorUptimeDay.objects.update_or_create(
                monitor_id=row["monitor_id"],
                day=day,
                defaults={
                    "organization_id": row["organization_id"],
                    "total_checks": total,
                    "up_checks": row["up"] or 0,
                    "degraded_checks": row["degraded"] or 0,
                    "down_checks": row["down"] or 0,
                    "uptime_pct": round((healthy / total) * 100, 2) if total else 100.0,
                    "avg_duration_ms": int(row["avg_ms"] or 0),
                    "max_duration_ms": int(row["max_ms"] or 0),
                },
            )
            written += 1
    return written


def reap_stuck_monitors(max_seconds: int = 900) -> int:
    """Clear in-flight markers left by crashed workers so the monitor can run again."""
    cutoff = timezone.now() - timedelta(seconds=max_seconds)
    return HealthMonitor.objects.filter(in_progress=True, in_progress_since__lte=cutoff).update(
        in_progress=False, in_progress_since=None
    )
