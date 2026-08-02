"""Database models for analytics."""

from django.db import models

from organizations.models import Organization, TimeStampedModel


class ClickRollup(TimeStampedModel):
    """Daily aggregate of short-link click events, sliced by device/geo dimensions."""

    class Device(models.TextChoices):
        DESKTOP = "desktop", "Desktop"
        MOBILE = "mobile", "Mobile"
        TABLET = "tablet", "Tablet"
        BOT = "bot", "Bot"
        UNKNOWN = "unknown", "Unknown"

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="click_rollups"
    )
    short_link = models.ForeignKey(
        "shortlinks.ShortLink", on_delete=models.CASCADE, related_name="rollups"
    )
    day = models.DateField()
    device = models.CharField(max_length=16, choices=Device.choices, default=Device.UNKNOWN)
    browser = models.CharField(max_length=32, blank=True)
    country = models.CharField(max_length=2, blank=True)  # ISO 3166-1 alpha-2, "" if unknown
    referrer_host = models.CharField(max_length=255, blank=True)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [("short_link", "day", "device", "browser", "country", "referrer_host")]

    def __str__(self) -> str:
        return f"{self.short_link_id} {self.day} {self.device} x{self.count}"
