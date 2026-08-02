"""Database models for sitemaps."""

from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace
from urls.models import URLAsset


class SitemapSubscription(TimeStampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        FAILED = "failed", "Failed"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="sitemap_subscriptions")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="sitemap_subscriptions")
    url_asset = models.ForeignKey(URLAsset, on_delete=models.CASCADE, related_name="sitemap_subscriptions")
    poll_interval_seconds = models.PositiveIntegerField(default=3600)
    next_poll_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    in_progress = models.BooleanField(default=False)
    in_progress_since = models.DateTimeField(null=True, blank=True)
    last_polled_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    failure_count = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)


class SitemapURLSnapshot(TimeStampedModel):
    subscription = models.ForeignKey(SitemapSubscription, on_delete=models.CASCADE, related_name="url_snapshots")
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="sitemap_url_snapshots")
    url = models.TextField()
    lastmod = models.CharField(max_length=128, blank=True)
    content_hash = models.CharField(max_length=64)
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)
    removed = models.BooleanField(default=False)

    class Meta:
        unique_together = [("subscription", "url")]
