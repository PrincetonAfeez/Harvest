"""Database models for audit."""

from django.conf import settings
from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace


class AuditEventImmutable(Exception):
    """Raised on any attempt to mutate or delete an audit record."""


class AuditEvent(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="audit_events")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, null=True, blank=True, related_name="audit_events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    event_type = models.CharField(max_length=64)
    reason = models.CharField(max_length=255, blank=True)
    target_type = models.CharField(max_length=64, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    payload = models.JSONField(default=dict, blank=True)

    def save(self, *args, **kwargs):
        # Append-only: enforced in code, not merely by convention. Retention
        # trimming uses a queryset delete (see ops.tasks.cleanup_expired_artifacts),
        # which intentionally bypasses this instance-level guard.
        if self.pk is not None:
            raise AuditEventImmutable("Audit events are append-only and cannot be modified.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AuditEventImmutable("Audit events are append-only and cannot be deleted individually.")


class OrganizationDeletionRecord(TimeStampedModel):
    """Tombstone that OUTLIVES the deleted organization.

    An AuditEvent FK'd to the org is cascaded away with it, taking the record of
    the deletion with it. This model deliberately holds no FK — only a snapshot —
    so the erasure remains provable after the tenant is gone.
    """

    organization_id_snapshot = models.BigIntegerField(db_index=True)
    organization_slug = models.CharField(max_length=255)
    organization_name = models.CharField(max_length=255)
    requested_by = models.CharField(max_length=255, blank=True)
    reason = models.CharField(max_length=255, blank=True)
    deleted_counts = models.JSONField(default=dict, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)


class DomainEvent(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="domain_events")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, null=True, blank=True, related_name="domain_events")
    event_type = models.CharField(max_length=64)
    aggregate_type = models.CharField(max_length=64)
    aggregate_id = models.CharField(max_length=64)
    payload = models.JSONField(default=dict, blank=True)


class OutboxEvent(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="outbox_events")
    event_type = models.CharField(max_length=64)
    payload = models.JSONField(default=dict, blank=True)
    available_at = models.DateTimeField()
    processed_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)


class SiemStream(TimeStampedModel):
    """Streams audit events to an external SIEM/webhook (Splunk, Datadog, etc.)."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="siem_streams")
    name = models.CharField(max_length=255, default="SIEM")
    endpoint_url = models.URLField(max_length=1024)
    is_active = models.BooleanField(default=True)
    last_streamed_id = models.BigIntegerField(default=0)
