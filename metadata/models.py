"""Database models for metadata."""

from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace
from urls.models import URLAsset


class MetadataSnapshot(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="metadata_snapshots")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="metadata_snapshots")
    url_asset = models.ForeignKey(URLAsset, on_delete=models.CASCADE, related_name="metadata_snapshots")
    title = models.CharField(max_length=512, blank=True)
    meta_description = models.TextField(blank=True)
    canonical_url = models.TextField(blank=True)
    open_graph = models.JSONField(default=dict, blank=True)
    twitter_card = models.JSONField(default=dict, blank=True)
    headings = models.JSONField(default=dict, blank=True)
    language = models.CharField(max_length=64, blank=True)
    favicon_url = models.TextField(blank=True)
    content_type = models.CharField(max_length=255, blank=True)
    content_length = models.PositiveIntegerField(null=True, blank=True)
    content_hash = models.CharField(max_length=64, blank=True)
    change_summary = models.TextField(blank=True)
    extractor_version = models.CharField(max_length=32, default="1")


class ContentSnapshot(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="content_snapshots")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="content_snapshots")
    url_asset = models.ForeignKey(URLAsset, on_delete=models.CASCADE, related_name="content_snapshots")
    html_hash = models.CharField(max_length=64, blank=True)
    canonical_hash = models.CharField(max_length=64)
    text_hash = models.CharField(max_length=64, blank=True)
    text_preview = models.TextField(blank=True)
    word_count = models.PositiveIntegerField(default=0)
    heading_counts = models.JSONField(default=dict, blank=True)
    link_counts = models.JSONField(default=dict, blank=True)
    extracted_links = models.JSONField(default=list, blank=True)
    quality_flags = models.JSONField(default=list, blank=True)
    object_storage_key = models.CharField(max_length=512, blank=True)
