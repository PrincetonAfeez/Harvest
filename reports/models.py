"""Database models for reports."""

from django.db import models

from organizations.models import Organization, TimeStampedModel


class ScheduledReport(TimeStampedModel):
    class ReportType(models.TextChoices):
        UPTIME = "uptime", "Uptime"
        USAGE = "usage", "Usage"
        LINKS = "links", "Links"

    class Cadence(models.TextChoices):
        DAILY = "daily", "Daily"
        WEEKLY = "weekly", "Weekly"
        MONTHLY = "monthly", "Monthly"

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="scheduled_reports"
    )
    name = models.CharField(max_length=255)
    report_type = models.CharField(
        max_length=20, choices=ReportType.choices, default=ReportType.UPTIME
    )
    cadence = models.CharField(
        max_length=20, choices=Cadence.choices, default=Cadence.WEEKLY
    )
    recipients = models.CharField(max_length=1024)  # comma-separated emails
    enabled = models.BooleanField(default=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    next_run_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["enabled", "next_run_at"])]

    def __str__(self) -> str:
        return f"{self.name} ({self.cadence} {self.report_type})"


class ReportRun(TimeStampedModel):
    report = models.ForeignKey(ScheduledReport, on_delete=models.CASCADE, related_name="runs")
    period_start = models.DateTimeField()
    period_end = models.DateTimeField()
    payload = models.JSONField(default=dict, blank=True)
    delivered = models.BooleanField(default=False)

    @property
    def organization(self):
        return self.report.organization
