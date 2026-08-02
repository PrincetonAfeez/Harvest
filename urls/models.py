"""Database models for urls."""

from django.conf import settings
from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace


class URLAsset(TimeStampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        ARCHIVED = "archived", "Archived"
        BLOCKED = "blocked", "Blocked"
        DELETED = "deleted", "Deleted"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="url_assets")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="url_assets")
    public_id = models.CharField(max_length=32, unique=True)
    original_url = models.TextField()
    normalized_url = models.TextField()
    canonical_url = models.TextField(blank=True)
    scheme = models.CharField(max_length=12)
    hostname = models.CharField(max_length=255)
    registered_domain = models.CharField(max_length=255)
    port = models.PositiveIntegerField(null=True, blank=True)
    path = models.TextField(blank=True)
    query_hash = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    risk_flags = models.JSONField(default=list, blank=True)
    tags = models.ManyToManyField("Tag", related_name="assets", blank=True)
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["organization", "workspace", "status"]),
            models.Index(fields=["organization", "hostname"]),
        ]
        unique_together = [("organization", "workspace", "normalized_url")]

    def __str__(self) -> str:
        return self.normalized_url


class Tag(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="tags")
    name = models.CharField(max_length=64)
    color = models.CharField(max_length=16, blank=True)

    class Meta:
        unique_together = [("organization", "name")]

    def __str__(self) -> str:
        return self.name


class Collection(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="collections")
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    assets = models.ManyToManyField(URLAsset, related_name="collections", blank=True)

    class Meta:
        unique_together = [("organization", "name")]
