"""Database models for redirects."""

from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace
from urls.models import URLAsset


class RedirectTrace(TimeStampedModel):
    class Status(models.TextChoices):
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        LOOP = "loop", "Loop"
        BLOCKED = "blocked", "Blocked"
        TIMEOUT = "timeout", "Timeout"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="redirect_traces")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="redirect_traces")
    url_asset = models.ForeignKey(URLAsset, on_delete=models.CASCADE, related_name="redirect_traces")
    requested_url = models.TextField()
    final_url = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.COMPLETED)
    hop_count = models.PositiveIntegerField(default=0)
    total_duration = models.FloatField(default=0)
    trace_version = models.CharField(max_length=32, default="1")


class RedirectHop(TimeStampedModel):
    trace = models.ForeignKey(RedirectTrace, on_delete=models.CASCADE, related_name="hops")
    sequence_number = models.PositiveIntegerField()
    source_url = models.TextField()
    status_code = models.PositiveIntegerField()
    location = models.TextField()
    resolved_target_url = models.TextField()
    hostname = models.CharField(max_length=255, blank=True)
    domain = models.CharField(max_length=255, blank=True)
    timing = models.JSONField(default=dict, blank=True)
    risk_flags = models.JSONField(default=list, blank=True)

    class Meta:
        unique_together = [("trace", "sequence_number")]
