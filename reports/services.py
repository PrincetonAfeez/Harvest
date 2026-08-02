"""Domain services for reports."""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db.models import Count, Q, Sum
from django.utils import timezone

from monitoring.models import Incident, MonitorCheck
from organizations.models import UsageLedger
from shortlinks.models import ClickEvent

from .models import ReportRun, ScheduledReport

logger = logging.getLogger(__name__)

_HEALTHY_RESULTS = (MonitorCheck.Result.UP, MonitorCheck.Result.DEGRADED)

_CADENCE_DAYS = {
    ScheduledReport.Cadence.DAILY: 1,
    ScheduledReport.Cadence.WEEKLY: 7,
    ScheduledReport.Cadence.MONTHLY: 30,
}


def cadence_delta(cadence: str) -> timedelta:
    """Length of the reporting window for a cadence."""
    return timedelta(days=_CADENCE_DAYS.get(cadence, 7))


def _window(report: ScheduledReport, now=None) -> tuple:
    now = now or timezone.now()
    return now - cadence_delta(report.cadence), now


def _build_uptime(organization, start, end) -> dict:
    monitors = []
    checks = MonitorCheck.objects.filter(
        organization=organization, scheduled_time__gte=start, scheduled_time__lt=end
    )
    for row in checks.values("monitor", "monitor__name").annotate(
        total=Count("id"),
        healthy=Count("id", filter=Q(result__in=_HEALTHY_RESULTS)),
    ):
        total = row["total"] or 0
        healthy = row["healthy"] or 0
        uptime_pct = round(100.0 * healthy / total, 2) if total else 0.0
        monitors.append(
            {
                "monitor_id": row["monitor"],
                "name": row["monitor__name"],
                "checks": total,
                "healthy": healthy,
                "uptime_pct": uptime_pct,
            }
        )
    incidents_opened = Incident.objects.filter(
        organization=organization, created_at__gte=start, created_at__lt=end
    ).count()
    return {"monitors": monitors, "incidents_opened": incidents_opened}


def _build_usage(organization, start, end) -> dict:
    rows = (
        UsageLedger.objects.filter(
            organization=organization,
            occurred_on__gte=start.date(),
            occurred_on__lte=end.date(),
        )
        .values("metric")
        .annotate(total=Sum("quantity"))
        .order_by("metric")
    )
    return {"metrics": {row["metric"]: int(row["total"] or 0) for row in rows}}


def _build_links(organization, start, end, top_n: int = 5) -> dict:
    events = ClickEvent.objects.filter(
        organization=organization,
        is_bot=False,
        created_at__gte=start,
        created_at__lt=end,
    )
    total_clicks = events.count()
    top = (
        events.values("short_link", "short_link__short_code")
        .annotate(clicks=Count("id"))
        .order_by("-clicks")[:top_n]
    )
    top_links = [
        {
            "short_link_id": row["short_link"],
            "short_code": row["short_link__short_code"],
            "clicks": row["clicks"],
        }
        for row in top
    ]
    return {"total_clicks": total_clicks, "top_links": top_links}


def build_report(report: ScheduledReport, now=None) -> dict:
    """Compile a summary dict for the report's organization over its cadence window."""
    start, end = _window(report, now=now)
    organization = report.organization
    summary = {
        "report_type": report.report_type,
        "cadence": report.cadence,
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
    }
    if report.report_type == ScheduledReport.ReportType.UPTIME:
        summary.update(_build_uptime(organization, start, end))
    elif report.report_type == ScheduledReport.ReportType.USAGE:
        summary.update(_build_usage(organization, start, end))
    elif report.report_type == ScheduledReport.ReportType.LINKS:
        summary.update(_build_links(organization, start, end))
    return summary


def _recipients(report: ScheduledReport) -> list[str]:
    return [addr.strip() for addr in (report.recipients or "").split(",") if addr.strip()]


def _render_body(report: ScheduledReport, payload: dict) -> str:
    lines = [
        f"{report.name}",
        f"Type: {payload.get('report_type')}  Cadence: {payload.get('cadence')}",
        f"Window: {payload.get('period_start')} -> {payload.get('period_end')}",
        "",
    ]
    if report.report_type == ScheduledReport.ReportType.UPTIME:
        lines.append(f"Incidents opened: {payload.get('incidents_opened', 0)}")
        lines.append("Uptime by monitor:")
        for m in payload.get("monitors", []):
            lines.append(f"  - {m['name']}: {m['uptime_pct']}% ({m['healthy']}/{m['checks']} checks)")
    elif report.report_type == ScheduledReport.ReportType.USAGE:
        lines.append("Usage by metric:")
        for metric, total in payload.get("metrics", {}).items():
            lines.append(f"  - {metric}: {total}")
    elif report.report_type == ScheduledReport.ReportType.LINKS:
        lines.append(f"Total clicks (excluding bots): {payload.get('total_clicks', 0)}")
        lines.append("Top links:")
        for link in payload.get("top_links", []):
            lines.append(f"  - {link['short_code']}: {link['clicks']} clicks")
    return "\n".join(lines)


def claim_due_reports(now=None, limit: int = 100) -> list[ScheduledReport]:
    """Atomically claim due reports with a short lease (not a full cadence)."""
    from django.db import transaction

    now = now or timezone.now()
    claimed: list[ScheduledReport] = []
    with transaction.atomic():
        due = list(
            ScheduledReport.objects.select_for_update(skip_locked=True)
            .filter(enabled=True, next_run_at__lte=now)
            .order_by("next_run_at")[:limit]
        )
        for report in due:
            # Short lease so a crashed worker retries soon; full cadence advances on success.
            report.next_run_at = now + timezone.timedelta(minutes=15)
            report.save(update_fields=["next_run_at", "updated_at"])
            claimed.append(report)
    return claimed


def run_report(report: ScheduledReport, now=None) -> ReportRun:
    """Build the payload, persist a ReportRun, and email it to the recipients."""
    now = now or timezone.now()
    start, end = _window(report, now=now)
    payload = build_report(report, now=now)

    run = ReportRun.objects.create(
        report=report,
        period_start=start,
        period_end=end,
        payload=payload,
    )

    recipients = _recipients(report)
    delivered = False
    if recipients:
        subject = f"[Harvest] {report.cadence} {report.report_type} report"
        body = _render_body(report, payload)
        try:
            send_mail(
                subject=subject,
                message=body,
                from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "reports@harvest.invalid"),
                recipient_list=recipients,
                fail_silently=False,
            )
            delivered = True
        except Exception as exc:  # noqa: BLE001 - delivery failure is recorded, not raised
            logger.warning("Failed to send report %s: %s", report.pk, exc)
            # Retry soon — do not skip an entire cadence on SMTP failure.
            report.next_run_at = now + timezone.timedelta(minutes=15)
            report.save(update_fields=["next_run_at", "updated_at"])

    run.delivered = delivered
    run.save(update_fields=["delivered", "updated_at"])

    if delivered or not recipients:
        report.last_sent_at = now
        report.next_run_at = now + cadence_delta(report.cadence)
        report.save(update_fields=["last_sent_at", "next_run_at", "updated_at"])
    return run


def due_reports(now=None):
    """Enabled reports whose next_run_at has arrived (read-only; prefer claim_due_reports)."""
    now = now or timezone.now()
    return ScheduledReport.objects.filter(enabled=True, next_run_at__lte=now)
