"""Database models for customdomains."""

import secrets

from django.db import models

from organizations.models import Organization, TimeStampedModel

PENDING_DOMAIN_TTL_DAYS = 7


def default_verification_token() -> str:
    """Named callable so Django migrations can serialize the field default."""
    return secrets.token_urlsafe(16)


class CustomDomain(TimeStampedModel):
    class DNSStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        VERIFIED = "verified", "Verified"
        FAILED = "failed", "Failed"

    class TLSStatus(models.TextChoices):
        NONE = "none", "None"
        PENDING = "pending", "Pending"
        ISSUED = "issued", "Issued"
        FAILED = "failed", "Failed"

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="custom_domains"
    )
    # Globally unique among verified domains; pending rows may be reclaimed after TTL.
    domain = models.CharField(max_length=255, db_index=True)
    verification_token = models.CharField(max_length=64, default=default_verification_token)
    dns_status = models.CharField(
        max_length=20, choices=DNSStatus.choices, default=DNSStatus.PENDING
    )
    tls_status = models.CharField(
        max_length=20, choices=TLSStatus.choices, default=TLSStatus.NONE
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            # One row per domain name globally — serializes pending claims and verifies.
            models.UniqueConstraint(fields=["domain"], name="uniq_custom_domain_name"),
        ]

    def __str__(self) -> str:
        return self.domain
