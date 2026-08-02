"""Database models for fetching."""

from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace
from urls.models import URLAsset


class FetchSnapshot(TimeStampedModel):
    class FailureCategory(models.TextChoices):
        NONE = "", "None"
        POLICY_BLOCK = "policy_block", "Policy block"
        DNS = "dns", "DNS"
        TIMEOUT = "timeout", "Timeout"
        NETWORK = "network", "Network"
        RESPONSE_TOO_LARGE = "response_too_large", "Response too large"
        HTTP = "http", "HTTP"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="fetch_snapshots")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="fetch_snapshots")
    url_asset = models.ForeignKey(URLAsset, on_delete=models.CASCADE, related_name="fetch_snapshots")
    requested_url = models.TextField()
    final_url = models.TextField(blank=True)
    status_code = models.PositiveIntegerField(null=True, blank=True)
    response_headers = models.JSONField(default=dict, blank=True)
    body_preview = models.TextField(blank=True)
    content_type = models.CharField(max_length=255, blank=True)
    content_length = models.PositiveIntegerField(null=True, blank=True)
    body_hash = models.CharField(max_length=64, blank=True)
    redirect_chain = models.JSONField(default=list, blank=True)
    dns_resolution = models.JSONField(default=dict, blank=True)
    resolved_ip_class = models.CharField(max_length=64, blank=True)
    timing = models.JSONField(default=dict, blank=True)
    robots_decision = models.CharField(max_length=64, blank=True)
    failure_category = models.CharField(max_length=64, choices=FailureCategory.choices, blank=True)
    failure_detail = models.TextField(blank=True)
