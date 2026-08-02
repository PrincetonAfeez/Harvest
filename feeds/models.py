"""Database models for feeds."""

from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace
from urls.models import URLAsset


class FeedSubscription(TimeStampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        FAILED = "failed", "Failed"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="feed_subscriptions")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="feed_subscriptions")
    url_asset = models.ForeignKey(URLAsset, on_delete=models.CASCADE, related_name="feed_subscriptions")
    title = models.CharField(max_length=255, blank=True)
    poll_interval_seconds = models.PositiveIntegerField(default=900)
    next_poll_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    in_progress = models.BooleanField(default=False)
    in_progress_since = models.DateTimeField(null=True, blank=True)
    last_polled_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    failure_count = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)


class FeedItem(TimeStampedModel):
    subscription = models.ForeignKey(FeedSubscription, on_delete=models.CASCADE, related_name="items")
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="feed_items")
    guid = models.CharField(max_length=512)
    url = models.TextField(blank=True)
    title = models.CharField(max_length=512, blank=True)
    author = models.CharField(max_length=255, blank=True)
    summary_hash = models.CharField(max_length=64, blank=True)
    content_hash = models.CharField(max_length=64, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)
    aged_out = models.BooleanField(default=False)
    removed = models.BooleanField(default=False)

    class Meta:
        unique_together = [("subscription", "guid")]
