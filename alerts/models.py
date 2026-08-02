"""Database models for alerts."""

from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace


class NotificationChannel(TimeStampedModel):
    class Kind(models.TextChoices):
        EMAIL = "email", "Email"
        WEBHOOK = "webhook", "Webhook"
        SLACK = "slack", "Slack"
        DISCORD = "discord", "Discord"
        TEAMS = "teams", "Microsoft Teams"
        PAGERDUTY = "pagerduty", "PagerDuty"
        SMS = "sms", "SMS"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="notification_channels")
    name = models.CharField(max_length=255)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.EMAIL)
    config = models.JSONField(default=dict, blank=True)  # {url|email|routing_key|phone}
    is_active = models.BooleanField(default=True)


class AlertRule(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="alert_rules")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, null=True, blank=True, related_name="alert_rules")
    name = models.CharField(max_length=255)
    event_type = models.CharField(max_length=64)
    destination = models.CharField(max_length=512, blank=True)
    channel = models.ForeignKey(NotificationChannel, on_delete=models.SET_NULL, null=True, blank=True, related_name="rules")
    is_active = models.BooleanField(default=True)
    suppression_seconds = models.PositiveIntegerField(default=300)


class AlertDelivery(TimeStampedModel):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        DEAD = "dead", "Dead-lettered"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="alert_deliveries")
    rule = models.ForeignKey(AlertRule, on_delete=models.CASCADE, related_name="deliveries")
    event_type = models.CharField(max_length=64)
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    error = models.TextField(blank=True)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    dedupe_key = models.CharField(max_length=128, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "next_attempt_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["rule", "dedupe_key"],
                condition=~models.Q(dedupe_key=""),
                name="uniq_delivery_per_rule_dedupe",
            )
        ]
