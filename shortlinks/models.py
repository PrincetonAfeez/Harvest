"""Database models for shortlinks."""

from django.conf import settings
from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace
from urls.models import URLAsset


class ShortLink(TimeStampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        DISABLED = "disabled", "Disabled"
        EXPIRED = "expired", "Expired"
        DELETED = "deleted", "Deleted"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="short_links")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="short_links")
    url_asset = models.ForeignKey(URLAsset, on_delete=models.CASCADE, related_name="short_links")
    short_code = models.CharField(max_length=64, unique=True)
    custom_alias = models.CharField(max_length=64, blank=True)
    destination_url_snapshot = models.TextField()
    redirect_status = models.PositiveSmallIntegerField(default=302)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    expires_at = models.DateTimeField(null=True, blank=True)
    max_clicks = models.PositiveIntegerField(null=True, blank=True)
    require_interstitial = models.BooleanField(default=False)
    screening_status = models.CharField(max_length=32, default="clean")
    click_count = models.PositiveIntegerField(default=0)
    has_variants = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)


class ClickEvent(TimeStampedModel):
    short_link = models.ForeignKey(ShortLink, on_delete=models.CASCADE, related_name="click_events")
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="click_events")
    user_agent = models.TextField(blank=True)
    ip_hash = models.CharField(max_length=64, blank=True)
    referrer = models.TextField(blank=True)
    is_bot = models.BooleanField(default=False)


class AbuseReport(TimeStampedModel):
    short_link = models.ForeignKey(ShortLink, on_delete=models.CASCADE, related_name="abuse_reports")
    reporter_email = models.EmailField(blank=True)
    reason = models.TextField()
    resolved = models.BooleanField(default=False)


class LinkVariant(TimeStampedModel):
    """A/B rotation and geo/device targeting for a short link."""

    class Device(models.TextChoices):
        ANY = "any", "Any"
        DESKTOP = "desktop", "Desktop"
        MOBILE = "mobile", "Mobile"
        TABLET = "tablet", "Tablet"

    short_link = models.ForeignKey(ShortLink, on_delete=models.CASCADE, related_name="variants")
    destination_url = models.TextField()
    weight = models.PositiveIntegerField(default=1)
    target_device = models.CharField(max_length=8, choices=Device.choices, default=Device.ANY)
    target_country = models.CharField(max_length=2, blank=True)  # ISO code; blank = any
    is_active = models.BooleanField(default=True)
