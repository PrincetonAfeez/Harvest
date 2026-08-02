"""Celery tasks for ops."""

import logging

from celery import shared_task
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger("harvest.ops")


def _rollup_before_sweep() -> int:
    """Ensure every day about to lose its raw checks has an uptime rollup first."""
    from django.utils import timezone as tz

    from monitoring.models import MonitorCheck
    from monitoring.services import rollup_uptime

    oldest = MonitorCheck.objects.order_by("scheduled_time").values_list("scheduled_time", flat=True).first()
    if oldest is None:
        return 0
    span_days = max(1, (tz.now().date() - oldest.date()).days + 1)
    return rollup_uptime(days_back=min(span_days, 3650))


def _delete_heartbeat_events(event_cutoff) -> int:
    from heartbeats.models import HeartbeatEvent

    return HeartbeatEvent.objects.filter(created_at__lt=event_cutoff).delete()[0]


@shared_task
def cleanup_expired_artifacts() -> dict:
    """Enforce the retention windows in docs/data-policy.md.

    Ordering matters: the expensive raw body expires first, while the cheap
    canonical hash/summary that change-detection diffs against is retained until
    the snapshot window closes — a retention sweep must never delete the thing a
    diff depends on (spec §20).
    """
    from alerts.models import AlertDelivery
    from audit.models import AuditEvent, DomainEvent, OutboxEvent
    from fetching.models import FetchSnapshot
    from jobs.models import JobRun
    from metadata.models import ContentSnapshot, MetadataSnapshot
    from monitoring.models import MonitorCheck
    from redirects.models import RedirectTrace
    from shortlinks.models import AbuseReport, ClickEvent

    now = timezone.now()
    raw_cutoff = now - timezone.timedelta(days=settings.HARVEST_RAW_BODY_RETENTION_DAYS)
    snap_cutoff = now - timezone.timedelta(days=settings.HARVEST_SNAPSHOT_RETENTION_DAYS)
    event_cutoff = now - timezone.timedelta(days=settings.HARVEST_EVENT_RETENTION_DAYS)
    audit_cutoff = now - timezone.timedelta(days=settings.HARVEST_AUDIT_RETENTION_DAYS)

    result = {
        # Stage 1: drop heavy raw bodies, keep the comparison baseline.
        "cleared_raw_bodies": FetchSnapshot.objects.filter(created_at__lt=raw_cutoff)
        .exclude(body_preview="")
        .update(body_preview=""),
        # Stage 2: snapshots past the evidence window.
        "fetch_snapshots": FetchSnapshot.objects.filter(created_at__lt=snap_cutoff).delete()[0],
        "metadata_snapshots": MetadataSnapshot.objects.filter(created_at__lt=snap_cutoff).delete()[0],
        "content_snapshots": ContentSnapshot.objects.filter(created_at__lt=snap_cutoff).delete()[0],
        "redirect_traces": RedirectTrace.objects.filter(created_at__lt=snap_cutoff).delete()[0],
        # Roll up BEFORE deleting checks (event retention window).
        "uptime_days_written": _rollup_before_sweep(),
        "monitor_checks": MonitorCheck.objects.filter(created_at__lt=event_cutoff).delete()[0],
        # Stage 3: high-volume operational events (incl. public abuse-report PII).
        "click_events": ClickEvent.objects.filter(created_at__lt=event_cutoff).delete()[0],
        "abuse_reports": AbuseReport.objects.filter(created_at__lt=event_cutoff).delete()[0],
        "job_runs": JobRun.objects.filter(created_at__lt=event_cutoff).delete()[0],
        "alert_deliveries": AlertDelivery.objects.filter(created_at__lt=event_cutoff).delete()[0],
        "domain_events": DomainEvent.objects.filter(created_at__lt=event_cutoff).delete()[0],
        "outbox_events": OutboxEvent.objects.filter(
            created_at__lt=event_cutoff, processed_at__isnull=False
        ).delete()[0],
        "heartbeat_events": _delete_heartbeat_events(event_cutoff),
        # Stage 4: audit trail has its own (much longer) window.
        "audit_events": AuditEvent.objects.filter(created_at__lt=audit_cutoff).delete()[0],
    }
    logger.info("Retention sweep complete: %s", result)
    return result


@shared_task
def monitor_queue_health() -> dict:
    """Surface dead-lettered work and queue backlog instead of letting it rot silently.

    Emits a QueueHealthDegraded domain event (routable to any alert channel) when
    failures or backlog cross thresholds.
    """
    from alerts.models import AlertDelivery
    from audit.models import OutboxEvent
    from audit.services import emit_event
    from jobs.models import JobRun
    from organizations.models import Organization

    now = timezone.now()
    window = now - timezone.timedelta(hours=1)
    stats = {
        "failed_jobs": JobRun.objects.filter(status=JobRun.Status.FAILED, updated_at__gte=window).count(),
        "dead_alert_deliveries": AlertDelivery.objects.filter(status=AlertDelivery.Status.DEAD, updated_at__gte=window).count(),
        "outbox_backlog": OutboxEvent.objects.filter(processed_at__isnull=True, available_at__lte=now).count(),
        "outbox_stuck": OutboxEvent.objects.filter(
            processed_at__isnull=True, available_at__lte=now - timezone.timedelta(minutes=30)
        ).count(),
    }
    degraded = (
        stats["failed_jobs"] > 0
        or stats["dead_alert_deliveries"] > 0
        or stats["outbox_stuck"] > 0
        or stats["outbox_backlog"] > 1000
    )
    if degraded:
        logger.warning("Queue health degraded: %s", stats)
        for organization in Organization.objects.filter(is_suspended=False):
            if JobRun.objects.filter(organization=organization, status=JobRun.Status.FAILED, updated_at__gte=window).exists():
                emit_event(organization, "QueueHealthDegraded", "Organization", organization.id, stats)
    stats["degraded"] = degraded
    return stats
