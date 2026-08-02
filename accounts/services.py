"""Domain services for accounts."""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from audit.services import emit_event, record_audit
from organizations.models import Membership, Organization, Workspace

from .models import EmailVerification, Invitation, SSOConnection


def _unique_org_slug(base: str) -> str:
    base = slugify(base) or "org"
    slug = base
    i = 1
    while Organization.objects.filter(slug=slug).exists():
        i += 1
        slug = f"{base}-{i}"
    return slug


@transaction.atomic
def register_organization(email: str, password: str, org_name: str, full_name: str = ""):
    """Self-serve signup: create user + org + workspace + owner membership + free plan."""
    User = get_user_model()
    if User.objects.filter(username=email).exists():
        raise ValueError("An account with this email already exists.")
    user = User.objects.create_user(username=email, email=email, password=password)
    if full_name:
        user.first_name = full_name[:150]
        user.save(update_fields=["first_name"])
    organization = Organization.objects.create(name=org_name or email, slug=_unique_org_slug(org_name or email))
    workspace = Workspace.objects.create(organization=organization, name="Default", slug="default")
    Membership.objects.create(organization=organization, user=user, role=Membership.Role.OWNER)

    from billing.services import ensure_free_subscription

    ensure_free_subscription(organization)

    verification = EmailVerification.issue(user)
    _send_verification(user, verification)
    record_audit(organization, "OrganizationRegistered", actor=user, target_type="Organization", target_id=organization.id)
    emit_event(organization, "OrganizationRegistered", "Organization", organization.id, {"email": email})
    return user, organization, workspace, verification


def _send_verification(user, verification) -> None:
    """Hand off to a retried task so a transient SMTP failure doesn't dead-end signup."""
    from .tasks import send_verification_email

    transaction.on_commit(lambda: send_verification_email.delay(user.email, verification.token))


def resend_verification(email: str) -> bool:
    """Re-issue a verification token. Returns False if already verified/unknown
    (callers must not leak which, to avoid account enumeration)."""
    User = get_user_model()
    user = User.objects.filter(username=email).first()
    if user is None:
        return False
    if EmailVerification.objects.filter(user=user, verified_at__isnull=False).exists():
        return False
    verification = EmailVerification.issue(user)
    _send_verification(user, verification)
    return True


def verify_email(token: str) -> bool:
    verification = EmailVerification.objects.filter(token=token).first()
    if verification is None or not verification.is_valid:
        return False
    verification.verified_at = timezone.now()
    verification.save(update_fields=["verified_at", "updated_at"])
    return True


def onboarding_status(organization: Organization) -> dict:
    """Activation checklist derived from real state."""
    from monitoring.models import HealthMonitor
    from urls.models import URLAsset

    owner_verified = EmailVerification.objects.filter(
        user__org_memberships__organization=organization,
        user__org_memberships__role=Membership.Role.OWNER,
        verified_at__isnull=False,
    ).exists()
    steps = {
        "verified_email": owner_verified,
        "added_url": URLAsset.objects.filter(organization=organization).exists(),
        "created_monitor": HealthMonitor.objects.filter(organization=organization).exists(),
        "invited_teammate": Invitation.objects.filter(organization=organization).exists()
        or Membership.objects.filter(organization=organization).count() > 1,
        "created_alert": organization.alert_rules.exists() if hasattr(organization, "alert_rules") else False,
    }
    steps["complete"] = all(steps.values())
    steps["progress"] = sum(1 for k, v in steps.items() if k != "complete" and v)
    return steps


def sso_login(email: str, assertion: str = "", external_id: str = "", allow_unsigned: bool = False) -> tuple:
    """SSO assertion consumer with JIT provisioning.

    SECURITY: an email alone is NOT a credential. The caller must present an
    assertion signed with the SSOConnection's signing_secret; unsigned logins are
    only possible when `allow_unsigned` is explicitly passed (dev/test only, and
    never in production — see harvest/settings.py HARVEST_SSO_ALLOW_UNSIGNED).
    """
    from .sso import verify_assertion

    email = (email or "").strip().lower()
    domain = email.split("@")[-1]
    matches = list(
        SSOConnection.objects.filter(email_domain=domain, is_active=True).select_related("organization")[:2]
    )
    if not matches:
        raise ValueError("No active SSO connection for this email domain.")
    if len(matches) > 1:
        raise ValueError("Multiple SSO connections claim this email domain; contact support.")
    connection = matches[0]
    if not allow_unsigned and not verify_assertion(connection, email, assertion):
        raise PermissionDenied("Invalid or expired SSO assertion.")
    User = get_user_model()
    user, _ = User.objects.get_or_create(username=email, defaults={"email": email})
    role = _safe_jit_role(connection.default_role)
    membership, _ = Membership.objects.get_or_create(
        organization=connection.organization, user=user, defaults={"role": role}
    )
    record_audit(connection.organization, "SSOLogin", actor=user, target_type="Membership", target_id=membership.id)
    return user, connection.organization, membership


_JIT_ALLOWED_ROLES = frozenset({"viewer", "analyst", "auditor"})
_SCIM_ALLOWED_ROLES = _JIT_ALLOWED_ROLES
_ROLE_RANK = {"viewer": 0, "auditor": 1, "analyst": 2, "admin": 3, "owner": 4}


def _safe_jit_role(role: str) -> str:
    role = (role or "viewer").strip().lower()
    if role not in _JIT_ALLOWED_ROLES:
        return "viewer"
    return role


def scim_provision_user(organization: Organization, email: str, active: bool = True, role: str = "viewer") -> Membership:
    """SCIM-style directory provisioning/deprovisioning."""
    from organizations.models import Membership as MembershipModel

    role = (role or "viewer").strip().lower()
    if role not in _SCIM_ALLOWED_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(sorted(_SCIM_ALLOWED_ROLES))}.")
    if role not in MembershipModel.Role.values:
        raise ValueError("Invalid role.")
    User = get_user_model()
    user, _ = User.objects.get_or_create(username=email, defaults={"email": email})
    if active:
        membership, created = Membership.objects.get_or_create(
            organization=organization, user=user, defaults={"role": role}
        )
        if not created and membership.role != role:
            current = membership.role
            # Never mutate owner/admin via SCIM (prevents IdP demotion of privileged roles).
            if current == MembershipModel.Role.OWNER:
                raise ValueError("Cannot change an organization owner role via SCIM; transfer ownership first.")
            if current == MembershipModel.Role.ADMIN:
                raise ValueError("Cannot change an organization admin role via SCIM.")
            membership.role = role
            membership.save(update_fields=["role", "updated_at"])
        record_audit(organization, "ScimUserProvisioned", target_type="Membership", target_id=membership.id)
        return membership
    existing = Membership.objects.filter(organization=organization, user=user).first()
    if existing is not None and existing.role == MembershipModel.Role.OWNER:
        raise ValueError("Cannot deprovision an organization owner via SCIM; transfer ownership first.")
    if existing is not None and existing.role == MembershipModel.Role.ADMIN:
        raise ValueError("Cannot deprovision an organization admin via SCIM.")
    Membership.objects.filter(organization=organization, user=user).delete()
    record_audit(organization, "ScimUserDeprovisioned", target_type="User", target_id=user.id)
    return None


def accept_invitation(token: str, user) -> Membership:
    from django.db import transaction

    from accounts.models import Invitation as InvitationModel

    raw = (token or "").strip()
    if not raw:
        raise ValueError("Invitation is invalid or expired.")
    token_hash = InvitationModel.hash_token(raw)
    with transaction.atomic():
        invitation = (
            Invitation.objects.select_for_update()
            .select_related("organization")
            .filter(token=token_hash)
            .first()
        )
        if invitation is None or not invitation.is_valid:
            raise ValueError("Invitation is invalid or expired.")
        user_email = (getattr(user, "email", None) or getattr(user, "username", "") or "").strip().lower()
        if user_email != invitation.email.strip().lower():
            raise ValueError("Invitation was issued for a different email address.")
        invite_role = invitation.role
        if invite_role == Membership.Role.OWNER:
            raise ValueError("Owner invitations are not supported.")
        membership, created = Membership.objects.select_for_update().get_or_create(
            organization=invitation.organization,
            user=user,
            defaults={"role": invite_role},
        )
        if not created:
            # Elevate (or match) to invite role, but never to owner via this path.
            current_rank = _ROLE_RANK.get(membership.role, 0)
            invite_rank = _ROLE_RANK.get(invite_role, 0)
            if invite_rank > current_rank and invite_role != Membership.Role.OWNER:
                membership.role = invite_role
                membership.save(update_fields=["role", "updated_at"])
        invitation.accepted_at = timezone.now()
        invitation.save(update_fields=["accepted_at", "updated_at"])
    record_audit(
        invitation.organization,
        "MembershipAccepted",
        actor=user,
        target_type="Membership",
        target_id=membership.id,
        payload={"role": membership.role},
    )
    return membership
