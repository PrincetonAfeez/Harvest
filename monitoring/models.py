"""Database models for monitoring."""

from django.db import models

from organizations.models import Organization, TimeStampedModel, Workspace
from urls.models import URLAsset


class HealthMonitor(TimeStampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        DISABLED = "disabled", "Disabled"

    class Method(models.TextChoices):
        GET = "GET", "GET"
        HEAD = "HEAD", "HEAD"

    class Type(models.TextChoices):
        HTTP = "http", "HTTP"
        KEYWORD = "keyword", "Keyword"
        SSL_CERT = "ssl_cert", "SSL certificate"
        TCP = "tcp", "TCP port"
        DNS = "dns", "DNS"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="health_monitors")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="health_monitors")
    url_asset = models.ForeignKey(URLAsset, on_delete=models.CASCADE, related_name="health_monitors")
    name = models.CharField(max_length=255)
    monitor_type = models.CharField(max_length=12, choices=Type.choices, default=Type.HTTP)
    method = models.CharField(max_length=4, choices=Method.choices, default=Method.GET)
    keyword = models.CharField(max_length=255, blank=True)
    keyword_should_be_present = models.BooleanField(default=True)
    cert_expiry_warn_days = models.PositiveIntegerField(default=14)
    target_port = models.PositiveIntegerField(null=True, blank=True)
    expected_dns_value = models.CharField(max_length=255, blank=True)
    check_interval_seconds = models.PositiveIntegerField(default=300)
    timeout_seconds = models.PositiveIntegerField(default=10)
    expected_status_min = models.PositiveIntegerField(default=200)
    expected_status_max = models.PositiveIntegerField(default=399)
    degraded_latency_ms = models.PositiveIntegerField(default=2000)
    failure_threshold = models.PositiveIntegerField(default=2)
    recovery_threshold = models.PositiveIntegerField(default=2)
    consecutive_failures = models.PositiveIntegerField(default=0)
    consecutive_successes = models.PositiveIntegerField(default=0)
    next_check_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    in_progress = models.BooleanField(default=False)
    in_progress_since = models.DateTimeField(null=True, blank=True)
    last_status_code = models.PositiveIntegerField(null=True, blank=True)
    last_failure_category = models.CharField(max_length=64, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "in_progress", "next_check_at"])]


class MonitorCheck(TimeStampedModel):
    class Result(models.TextChoices):
        UP = "up", "Up"
        DOWN = "down", "Down"
        DEGRADED = "degraded", "Degraded"
        TIMEOUT = "timeout", "Timeout"
        DNS_ERROR = "dns_error", "DNS error"
        TLS_ERROR = "tls_error", "TLS error"
        BLOCKED = "blocked", "Blocked by policy"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="monitor_checks")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="monitor_checks")
    monitor = models.ForeignKey(HealthMonitor, on_delete=models.CASCADE, related_name="checks")
    scheduled_time = models.DateTimeField()
    result = models.CharField(max_length=20, choices=Result.choices)
    status_code = models.PositiveIntegerField(null=True, blank=True)
    failure_category = models.CharField(max_length=64, blank=True)
    failure_attribution = models.CharField(max_length=64, default="target_side")
    duration_ms = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [("monitor", "scheduled_time")]


class MonitorUptimeDay(TimeStampedModel):
    """Daily uptime rollup.

    MonitorCheck rows are swept at HARVEST_SNAPSHOT_RETENTION_DAYS; without this,
    retention would silently truncate the history behind status pages and uptime
    reports. The rollup is computed before the sweep and kept indefinitely — it is
    cheap, and it is the thing customers actually see (spec §20: "Monitor checks are
    aggregated over time to control table size").
    """

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="uptime_days")
    monitor = models.ForeignKey(HealthMonitor, on_delete=models.CASCADE, related_name="uptime_days")
    day = models.DateField()
    total_checks = models.PositiveIntegerField(default=0)
    up_checks = models.PositiveIntegerField(default=0)
    degraded_checks = models.PositiveIntegerField(default=0)
    down_checks = models.PositiveIntegerField(default=0)
    uptime_pct = models.FloatField(default=100.0)
    avg_duration_ms = models.PositiveIntegerField(default=0)
    max_duration_ms = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [("monitor", "day")]
        indexes = [models.Index(fields=["organization", "day"])]


class Incident(TimeStampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        ACKNOWLEDGED = "acknowledged", "Acknowledged"
        RESOLVED = "resolved", "Resolved"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="incidents")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="incidents")
    monitor = models.ForeignKey(HealthMonitor, on_delete=models.CASCADE, related_name="incidents")
    opened_by_check = models.ForeignKey(MonitorCheck, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    resolved_by_check = models.ForeignKey(MonitorCheck, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    title = models.CharField(max_length=255)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
