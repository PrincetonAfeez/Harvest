"""Database models for oncall."""

from django.conf import settings
from django.db import models
from django.utils import timezone

from organizations.models import Organization, TimeStampedModel


class MaintenanceWindow(TimeStampedModel):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="maintenance_windows"
    )
    name = models.CharField(max_length=255)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return self.name

    @classmethod
    def is_muted(cls, organization: Organization, at=None) -> bool:
        """True if an active maintenance window for ``organization`` covers ``at``."""
        at = at or timezone.now()
        return cls.objects.filter(
            organization=organization,
            active=True,
            starts_at__lte=at,
            ends_at__gte=at,
        ).exists()


class OnCallSchedule(TimeStampedModel):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="oncall_schedules"
    )
    name = models.CharField(max_length=255)
    # Length of one rotation slot; defaults to a weekly (168h) rotation.
    rotation_hours = models.PositiveIntegerField(default=168)
    # The instant rotation slot 0 begins.
    anchor = models.DateTimeField()

    def __str__(self) -> str:
        return self.name


class OnCallMember(TimeStampedModel):
    schedule = models.ForeignKey(
        OnCallSchedule, on_delete=models.CASCADE, related_name="members"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="oncall_memberships"
    )
    order = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [("schedule", "user")]
        ordering = ["order", "id"]

    @property
    def organization(self) -> Organization:
        return self.schedule.organization


class EscalationPolicy(TimeStampedModel):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="escalation_policies"
    )
    name = models.CharField(max_length=255)

    def __str__(self) -> str:
        return self.name


class EscalationStep(TimeStampedModel):
    policy = models.ForeignKey(
        EscalationPolicy, on_delete=models.CASCADE, related_name="steps"
    )
    step_order = models.PositiveIntegerField()
    delay_minutes = models.PositiveIntegerField(default=0)
    # A step notifies either the current on-call of a schedule, or a fixed email.
    schedule = models.ForeignKey(
        OnCallSchedule, on_delete=models.SET_NULL, null=True, blank=True, related_name="escalation_steps"
    )
    target_email = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["step_order", "id"]

    @property
    def organization(self) -> Organization:
        return self.policy.organization
