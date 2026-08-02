"""Database models for accounts."""

import hashlib
import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone

from organizations.models import Organization, TimeStampedModel


class Invitation(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="invitations")
    email = models.EmailField()
    role = models.CharField(max_length=20, default="viewer")
    # SHA-256 hex of the raw bearer token. The plaintext is returned once at issue time.
    token = models.CharField(max_length=64, unique=True, db_index=True)
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    class Meta:
        unique_together = [("organization", "email")]

    @staticmethod
    def hash_token(raw: str) -> str:
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @classmethod
    def issue(cls, organization, email, role="viewer", invited_by=None, ttl_days=14) -> Invitation:
        from organizations.models import Membership

        allowed = {
            Membership.Role.VIEWER,
            Membership.Role.ANALYST,
            Membership.Role.ADMIN,
            Membership.Role.AUDITOR,
        } & set(Membership.Role.values)
        role = (role or Membership.Role.VIEWER).strip().lower()
        if role not in allowed:
            raise ValueError(f"Role must be one of: {', '.join(sorted(allowed))}.")
        from django.db import IntegrityError, transaction

        email_norm = (email or "").strip().lower()
        raw = secrets.token_urlsafe(32)
        invited = invited_by if getattr(invited_by, "is_authenticated", False) else None
        expires = timezone.now() + timezone.timedelta(days=ttl_days)
        with transaction.atomic():
            existing = (
                cls.objects.select_for_update()
                .filter(organization=organization, email=email_norm)
                .first()
            )
            if existing is not None:
                if existing.accepted_at is not None:
                    raise ValueError("An invitation for this email was already accepted.")
                # Re-issue: rotate token, refresh expiry/role (expired or pending).
                existing.token = cls.hash_token(raw)
                existing.role = role
                existing.invited_by = invited
                existing.expires_at = expires
                existing.save(update_fields=["token", "role", "invited_by", "expires_at", "updated_at"])
                existing.raw_token = raw  # ephemeral; never persisted
                return existing
            try:
                invitation = cls.objects.create(
                    organization=organization,
                    email=email_norm,
                    role=role,
                    token=cls.hash_token(raw),
                    invited_by=invited,
                    expires_at=expires,
                )
            except IntegrityError as exc:
                raise ValueError("An invitation for this email already exists.") from exc
        invitation.raw_token = raw  # ephemeral; never persisted
        return invitation

    @property
    def is_valid(self) -> bool:
        return self.accepted_at is None and self.expires_at > timezone.now()


def _verification_token() -> str:
    return secrets.token_urlsafe(24)


class EmailVerification(TimeStampedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="email_verifications")
    token = models.CharField(max_length=64, unique=True, db_index=True, default=_verification_token)
    verified_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    @classmethod
    def issue(cls, user, ttl_hours=48):
        return cls.objects.create(
            user=user,
            token=secrets.token_urlsafe(24),
            expires_at=timezone.now() + timezone.timedelta(hours=ttl_hours),
        )

    @property
    def is_valid(self) -> bool:
        return self.verified_at is None and self.expires_at > timezone.now()


class SSOConnection(TimeStampedModel):
    """Domain-routed SSO. Real SAML/OIDC IdP metadata plugs into `config`;
    the login flow here is a simulated assertion consumer (JIT provisioning)."""

    class Provider(models.TextChoices):
        OIDC = "oidc", "OIDC"
        SAML = "saml", "SAML"

    class Mode(models.TextChoices):
        OIDC_JWT = "oidc_jwt", "OIDC ID token (RS256, verified against IdP keys)"
        SHARED_SECRET = "shared_secret", "HMAC shared secret (dev/simulated only)"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="sso_connections")
    provider = models.CharField(max_length=8, choices=Provider.choices, default=Provider.OIDC)
    mode = models.CharField(max_length=16, choices=Mode.choices, default=Mode.OIDC_JWT)
    email_domain = models.CharField(max_length=255, db_index=True)  # e.g. "acme.com"
    # JIT provisioning role — elevated roles (owner/admin) are refused at login.
    default_role = models.CharField(max_length=20, default="analyst")
    is_active = models.BooleanField(default=True)

    def clean(self):
        from django.core.exceptions import ValidationError

        allowed = {"viewer", "analyst", "auditor"}
        if (self.default_role or "").strip().lower() not in allowed:
            raise ValidationError({"default_role": f"Must be one of: {', '.join(sorted(allowed))}."})
    # --- OIDC_JWT mode: the IdP's identity, used to validate the ID token ---
    issuer = models.CharField(max_length=512, blank=True)      # `iss` claim, e.g. https://acme.okta.com
    client_id = models.CharField(max_length=255, blank=True)   # `aud` claim
    jwks = models.JSONField(default=dict, blank=True)          # IdP public keys (JWKS document)
    # --- SHARED_SECRET mode only. Never returned by the API. ---
    signing_secret = models.CharField(max_length=128, default=_verification_token)
    config = models.JSONField(default=dict, blank=True)

    class Meta:
        # email_domain must be globally unique among active connections (enforced in clean/save).
        unique_together = [("organization", "email_domain")]
        constraints = [
            models.UniqueConstraint(
                fields=["email_domain"],
                condition=models.Q(is_active=True),
                name="uniq_active_sso_email_domain",
            ),
        ]


class ScimToken(TimeStampedModel):
    """Bearer token for SCIM user provisioning (simulated directory sync)."""

    import hashlib as _hashlib

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="scim_tokens")
    name = models.CharField(max_length=255, default="SCIM")
    token_hash = models.CharField(max_length=128, unique=True)
    is_active = models.BooleanField(default=True)

    @staticmethod
    def hash_token(raw: str) -> str:
        import hashlib

        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @classmethod
    def issue(cls, organization, name="SCIM"):
        raw = f"scim_{secrets.token_urlsafe(32)}"
        return cls.objects.create(organization=organization, name=name, token_hash=cls.hash_token(raw)), raw
