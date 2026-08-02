"""Database models for crawler."""

from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace


class CrawlJob(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        PAUSED = "paused", "Paused"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="crawl_jobs")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="crawl_jobs")
    seed_url = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    max_depth = models.PositiveIntegerField(default=2)
    max_pages = models.PositiveIntegerField(default=50)
    max_bytes = models.BigIntegerField(default=50_000_000)
    user_agent = models.CharField(max_length=255, default="HarvestBot/1.0 (+https://example.invalid/harvest)")
    pages_fetched = models.PositiveIntegerField(default=0)
    bytes_fetched = models.BigIntegerField(default=0)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)


class FrontierURL(TimeStampedModel):
    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        IN_PROGRESS = "in_progress", "In progress"
        FETCHED = "fetched", "Fetched"
        SKIPPED = "skipped", "Skipped"
        FAILED = "failed", "Failed"
        RETRY_SCHEDULED = "retry_scheduled", "Retry scheduled"

    crawl_job = models.ForeignKey(CrawlJob, on_delete=models.CASCADE, related_name="frontier")
    url = models.TextField()
    depth = models.PositiveIntegerField(default=0)
    state = models.CharField(max_length=20, choices=State.choices, default=State.PENDING)
    skip_reason = models.CharField(max_length=64, blank=True)
    status_code = models.PositiveIntegerField(null=True, blank=True)
    discovered_from = models.TextField(blank=True)

    class Meta:
        unique_together = [("crawl_job", "url")]
        indexes = [models.Index(fields=["crawl_job", "state"])]


class RobotsCache(TimeStampedModel):
    host = models.CharField(max_length=255, unique=True)
    body = models.TextField(blank=True)
    fetched_at = models.DateTimeField()
    expires_at = models.DateTimeField()
