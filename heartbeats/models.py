"""Database models for heartbeats."""

import secrets

from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace


def generate_ping_token() -> str:
    return secrets.token_urlsafe(32)


class Heartbeat(TimeStampedModel):
    class Status(models.TextChoices):
        UP = "up", "Up"
        DOWN = "down", "Down"
        PAUSED = "paused", "Paused"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="heartbeats")
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, null=True, blank=True, related_name="heartbeats"
    )
    name = models.CharField(max_length=255)
    period_seconds = models.PositiveIntegerField(default=3600)
    grace_seconds = models.PositiveIntegerField(default=300)
    ping_token = models.CharField(max_length=64, unique=True, db_index=True, default=generate_ping_token)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UP)
    last_ping_at = models.DateTimeField(null=True, blank=True)
    expected_by = models.DateTimeField(null=True, blank=True)
    consecutive_misses = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["status", "expected_by"])]

    def __str__(self) -> str:
        return self.name


class HeartbeatEvent(TimeStampedModel):
    class Kind(models.TextChoices):
        PING = "ping", "Ping"
        MISSED = "missed", "Missed"
        RECOVERED = "recovered", "Recovered"

    heartbeat = models.ForeignKey(Heartbeat, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    source_ip = models.CharField(max_length=64, blank=True)
