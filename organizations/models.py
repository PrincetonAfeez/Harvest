"""Database models for organizations."""

import hashlib
import secrets
from dataclasses import dataclass

from django.conf import settings
from django.db import models
from django.utils import timezone


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Organization(TimeStampedModel):
    name = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)
    is_suspended = models.BooleanField(default=False)
    # Tier-3 enterprise controls.
    api_allowed_cidrs = models.JSONField(default=list, blank=True)  # e.g. ["203.0.113.0/24"]; empty = allow all
    data_residency = models.CharField(max_length=8, default="us")

    def __str__(self) -> str:
        return self.name


class Workspace(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="workspaces")
    name = models.CharField(max_length=255)
    slug = models.SlugField()
    is_archived = models.BooleanField(default=False)

    class Meta:
        unique_together = [("organization", "slug")]

    def __str__(self) -> str:
        return f"{self.organization.slug}/{self.slug}"


class Membership(TimeStampedModel):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        ANALYST = "analyst", "Analyst"
        VIEWER = "viewer", "Viewer"
        AUDITOR = "auditor", "Auditor"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="org_memberships")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.VIEWER)

    class Meta:
        unique_together = [("organization", "user")]

    @property
    def can_mutate(self) -> bool:
        return self.role in {self.Role.OWNER, self.Role.ADMIN, self.Role.ANALYST}


class OrganizationAPIKey(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="api_keys")
    name = models.CharField(max_length=255)
    prefix = models.CharField(max_length=12, db_index=True)
    key_hash = models.CharField(max_length=128, unique=True)
    is_active = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    @staticmethod
    def hash_key(raw_key: str) -> str:
        return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    @classmethod
    def issue(
        cls, organization: Organization, name: str, *, expires_at=None, ttl_days: int = 365
    ) -> tuple[OrganizationAPIKey, str]:
        raw_key = f"hvst_{secrets.token_urlsafe(32)}"
        if expires_at is None and ttl_days is not None:
            expires_at = timezone.now() + timezone.timedelta(days=ttl_days)
        instance = cls.objects.create(
            organization=organization,
            name=name,
            prefix=raw_key[:12],
            key_hash=cls.hash_key(raw_key),
            expires_at=expires_at,
        )
        return instance, raw_key

    @classmethod
    def rotate(cls, key: "OrganizationAPIKey", *, name: str | None = None, ttl_days: int = 365):
        """Revoke ``key`` and issue a replacement for the same organization."""
        key.revoke()
        return cls.issue(key.organization, name or key.name, ttl_days=ttl_days)

    @property
    def is_expired(self) -> bool:
        return bool(self.expires_at and self.expires_at <= timezone.now())

    def revoke(self) -> None:
        self.is_active = False
        self.revoked_at = timezone.now()
        self.save(update_fields=["is_active", "revoked_at", "updated_at"])

    def mark_used(self) -> None:
        now = timezone.now()
        # Avoid a write on every request; refresh at most once a minute.
        if self.last_used_at and (now - self.last_used_at).total_seconds() < 60:
            return
        self.last_used_at = now
        self.save(update_fields=["last_used_at", "updated_at"])


class QuotaPolicy(TimeStampedModel):
    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="quota_policy")
    max_url_assets = models.PositiveIntegerField(default=10000)
    max_monitors = models.PositiveIntegerField(default=2000)
    max_daily_fetches = models.PositiveIntegerField(default=50000)
    max_daily_bytes = models.BigIntegerField(default=5_000_000_000)
    max_short_links = models.PositiveIntegerField(default=10000)


class UsageLedger(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="usage_ledger")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, null=True, blank=True, related_name="usage_ledger")
    metric = models.CharField(max_length=64)
    quantity = models.BigIntegerField(default=0)
    occurred_on = models.DateField(default=timezone.localdate)

    class Meta:
        unique_together = [("organization", "workspace", "metric", "occurred_on")]


class DomainPolicy(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="domain_policies")
    domain = models.CharField(max_length=255)
    allow_crawling = models.BooleanField(default=True)
    is_blocked = models.BooleanField(default=False)
    reason = models.CharField(max_length=255, blank=True)

    class Meta:
        unique_together = [("organization", "domain")]


@dataclass(frozen=True)
class TenantContext:
    organization: Organization
    workspace: Workspace | None
    actor: object | None = None
