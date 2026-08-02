"""Celery tasks for audit."""

import json
import logging

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from .models import AuditEvent, OutboxEvent, SiemStream

logger = logging.getLogger(__name__)

MAX_OUTBOX_ATTEMPTS = 10
CLAIM_LEASE_SECONDS = 120


@shared_task(name="audit.tasks.stream_audit_to_siem")
def stream_audit_to_siem(batch: int = 500) -> int:
    """Forward new audit events to each active SIEM stream (best-effort)."""
    from alerts.services import _post_webhook

    streamed = 0
    for stream in SiemStream.objects.filter(is_active=True).select_related("organization"):
        events = list(
            AuditEvent.objects.filter(organization=stream.organization, id__gt=stream.last_streamed_id).order_by("id")[:batch]
        )
        if not events:
            continue
        payload = json.dumps([
            {"id": e.id, "event_type": e.event_type, "target_type": e.target_type,
             "target_id": e.target_id, "created_at": e.created_at.isoformat()}
            for e in events
        ]).encode("utf-8")
        try:
            _post_webhook(stream.endpoint_url, payload)
        except Exception as exc:  # noqa: BLE001 - streaming is best-effort; retry next tick
            logger.error(
                "SIEM stream failed org=%s stream=%s: %s",
                stream.organization_id,
                stream.id,
                exc,
            )
            # Do not advance last_streamed_id on failure.
            continue
        stream.last_streamed_id = events[-1].id
        stream.save(update_fields=["last_streamed_id", "updated_at"])
        streamed += len(events)
    return streamed


@shared_task
def process_outbox(limit: int = 200) -> int:
    """Claim due outbox rows in a short transaction, then deliver outside the lock.

    Claiming bumps ``available_at`` into the future so a concurrent dispatcher
    won't pick the same row; delivery (network I/O) then happens without holding
    any row lock or transaction open (R4).
    """
    from alerts.services import deliver_for_event
    from audit.services import record_audit

    now = timezone.now()
    with transaction.atomic():
        events = list(
            OutboxEvent.objects.select_for_update(skip_locked=True)
            .filter(processed_at__isnull=True, available_at__lte=now)
            .order_by("available_at")[:limit]
        )
        claim_until = now + timezone.timedelta(seconds=CLAIM_LEASE_SECONDS)
        OutboxEvent.objects.filter(id__in=[e.id for e in events]).update(available_at=claim_until)

    processed = 0
    for event in events:
        try:
            deliver_for_event(event.organization, event.event_type, event.payload, dedupe_key=str(event.id))
            event.processed_at = timezone.now()
            event.save(update_fields=["processed_at", "updated_at"])
            processed += 1
        except Exception as exc:  # noqa: BLE001 - keep the outbox draining; back off this row
            logger.warning("Outbox delivery failed id=%s: %s", event.id, exc)
            event.attempts += 1
            if event.attempts >= MAX_OUTBOX_ATTEMPTS:
                event.processed_at = timezone.now()  # dead-letter: stop retrying
                logger.error("Outbox dead-lettered id=%s after %s attempts", event.id, event.attempts)
                try:
                    # Audit only — do not emit_event (would enqueue another outbox row).
                    record_audit(
                        event.organization,
                        "OutboxDeadLettered",
                        target_type="OutboxEvent",
                        target_id=event.id,
                        payload={"event_type": event.event_type, "attempts": event.attempts, "error": str(exc)[:500]},
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("Failed to audit OutboxDeadLettered for %s", event.id)
            else:
                event.available_at = timezone.now() + timezone.timedelta(seconds=min(3600, 2 ** event.attempts))
            event.save(update_fields=["attempts", "available_at", "processed_at", "updated_at"])
    return processed
