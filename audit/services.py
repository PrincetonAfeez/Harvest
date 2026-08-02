"""Domain services for audit."""

from django.utils import timezone

from .models import AuditEvent, DomainEvent, OutboxEvent


def record_audit(organization, event_type, actor=None, reason="", target_type="", target_id="", workspace=None, payload=None) -> AuditEvent:
    return AuditEvent.objects.create(
        organization=organization,
        workspace=workspace,
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        event_type=event_type,
        reason=reason,
        target_type=target_type,
        target_id=str(target_id),
        payload=payload or {},
    )


def emit_event(organization, event_type, aggregate_type, aggregate_id, payload=None, workspace=None) -> DomainEvent:
    """Record a domain fact and enqueue an outbox row in the same transaction (spec §21)."""
    payload = payload or {}
    event = DomainEvent.objects.create(
        organization=organization,
        workspace=workspace,
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=str(aggregate_id),
        payload=payload,
    )
    OutboxEvent.objects.create(
        organization=organization,
        event_type=event_type,
        payload={"aggregate_type": aggregate_type, "aggregate_id": str(aggregate_id), **payload},
        available_at=timezone.now(),
    )
    return event
