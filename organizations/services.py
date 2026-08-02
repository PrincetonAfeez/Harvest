"""Domain services for organizations."""

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from .models import Membership, Organization, QuotaPolicy, UsageLedger, Workspace


class QuotaExceeded(Exception):
    def __init__(self, dimension: str, message: str = "") -> None:
        self.dimension = dimension
        super().__init__(message or f"Quota exceeded: {dimension}")


def organization_for_user(user, organization_id: int | None = None) -> Organization:
    queryset = Organization.objects.filter(memberships__user=user, is_suspended=False).distinct()
    if organization_id:
        queryset = queryset.filter(id=organization_id)
        organization = queryset.first()
        if not organization:
            raise PermissionDenied("No organization access.")
        return organization
    # Multi-org users must pick an org explicitly (API: X-Organization-Id).
    orgs = list(queryset.order_by("id")[:2])
    if not orgs:
        raise PermissionDenied("No organization access.")
    if len(orgs) > 1:
        raise PermissionDenied(
            "Multiple organizations available; send X-Organization-Id to select one."
        )
    return orgs[0]


def workspace_for_user(user, workspace_id: int | None = None, organization: Organization | None = None) -> Workspace:
    queryset = Workspace.objects.filter(organization__memberships__user=user, is_archived=False).distinct()
    if organization is not None:
        queryset = queryset.filter(organization=organization)
    if workspace_id:
        queryset = queryset.filter(id=workspace_id)
    workspace = queryset.first()
    if not workspace:
        raise PermissionDenied("No workspace access.")
    return workspace


def require_mutation_role(user, organization: Organization) -> Membership:
    membership = Membership.objects.filter(user=user, organization=organization).first()
    if not membership or not membership.can_mutate:
        raise PermissionDenied("You do not have permission to change this organization.")
    return membership


def quota_policy_for(organization: Organization) -> QuotaPolicy:
    policy, _ = QuotaPolicy.objects.get_or_create(organization=organization)
    return policy


def export_organization(organization: Organization) -> dict:
    """Full tenant data export (GDPR-style access request).

    Covers customer-owned data, not just the audit trail. Secrets (API key
    hashes, SSO/SCIM secrets, channel configs) are deliberately excluded.
    """
    from alerts.models import AlertDelivery, AlertRule
    from audit.models import AuditEvent
    from feeds.models import FeedItem, FeedSubscription
    from monitoring.models import HealthMonitor, Incident
    from shortlinks.models import ShortLink
    from sitemaps.models import SitemapSubscription
    from urls.models import URLAsset

    def rows(queryset, fields):
        return list(queryset.filter(organization=organization).values(*fields))

    return {
        "organization": {"id": organization.id, "name": organization.name, "slug": organization.slug,
                         "data_residency": organization.data_residency, "created_at": organization.created_at.isoformat()},
        "workspaces": list(organization.workspaces.values("id", "name", "slug", "is_archived")),
        "members": list(
            Membership.objects.filter(organization=organization).values("user__username", "user__email", "role")
        ),
        "url_assets": rows(URLAsset.objects, ["id", "public_id", "original_url", "normalized_url", "status", "created_at"]),
        "monitors": rows(HealthMonitor.objects, ["id", "name", "monitor_type", "status", "check_interval_seconds"]),
        "incidents": rows(Incident.objects, ["id", "title", "status", "created_at", "resolved_at"]),
        "short_links": rows(ShortLink.objects, ["id", "short_code", "destination_url_snapshot", "status", "click_count"]),
        "feeds": rows(FeedSubscription.objects, ["id", "status", "last_success_at"]),
        "feed_items": list(FeedItem.objects.filter(organization=organization).values("guid", "title", "url")[:10000]),
        "sitemaps": rows(SitemapSubscription.objects, ["id", "status", "last_success_at"]),
        "alert_rules": rows(AlertRule.objects, ["id", "name", "event_type", "is_active"]),
        "alert_deliveries": rows(AlertDelivery.objects, ["id", "event_type", "status", "created_at"]),
        "usage": rows(UsageLedger.objects, ["metric", "quantity", "occurred_on"]),
        "audit_events": rows(AuditEvent.objects, ["event_type", "reason", "target_type", "target_id", "created_at"]),
        "exported_at": timezone.now().isoformat(),
    }


def delete_organization(organization: Organization, requested_by="", reason="") -> dict:
    """Erase a tenant and everything it owns, leaving a surviving tombstone.

    The audit record of a deletion cannot live on the org being deleted (it would
    cascade away with it), so an OrganizationDeletionRecord with no FK is written
    instead — the erasure stays provable after the tenant is gone.
    """
    from audit.models import OrganizationDeletionRecord

    snapshot = {
        "organization_id_snapshot": organization.id,
        "organization_slug": organization.slug,
        "organization_name": organization.name,
        "requested_by": str(requested_by or ""),
        "reason": reason or "",
    }
    with transaction.atomic():
        # Django's cascade removes every tenant-owned row (all customer models
        # FK organization with on_delete=CASCADE).
        _, counts = organization.delete()
        record = OrganizationDeletionRecord.objects.create(
            **snapshot,
            deleted_counts={k: v for k, v in counts.items()},
            completed_at=timezone.now(),
        )
    return {"record_id": record.id, "deleted": counts}


def record_usage(organization: Organization, metric: str, quantity: int = 1, workspace: Workspace | None = None) -> None:
    lookup = dict(organization=organization, workspace=workspace, metric=metric, occurred_on=timezone.localdate())
    # NULL workspace rows are not deduplicated by the unique_together (NULLs are
    # distinct in SQL), so guard against a race/duplicate rather than crashing on
    # MultipleObjectsReturned: increment an existing row by pk, else create one.
    existing_pk = UsageLedger.objects.filter(**lookup).values_list("pk", flat=True).first()
    if existing_pk is not None:
        UsageLedger.objects.filter(pk=existing_pk).update(quantity=F("quantity") + quantity)
        return
    try:
        UsageLedger.objects.create(quantity=quantity, **lookup)
    except IntegrityError:
        pk = UsageLedger.objects.filter(**lookup).values_list("pk", flat=True).first()
        if pk is not None:
            UsageLedger.objects.filter(pk=pk).update(quantity=F("quantity") + quantity)


def _usage_today(organization: Organization, metric: str) -> int:
    from django.db.models import Sum

    total = (
        UsageLedger.objects.filter(
            organization=organization, metric=metric, occurred_on=timezone.localdate()
        ).aggregate(total=Sum("quantity"))["total"]
        or 0
    )
    return int(total)


def _locked_quota_policy(organization: Organization) -> QuotaPolicy:
    policy = QuotaPolicy.objects.select_for_update().filter(organization=organization).first()
    if policy is None:
        policy = quota_policy_for(organization)
        policy = QuotaPolicy.objects.select_for_update().get(pk=policy.pk)
    return policy


def ensure_can_create_url_asset(organization: Organization) -> None:
    """Lock QuotaPolicy; when called inside an outer atomic(), the lock is held until that commits."""
    from urls.models import URLAsset

    with transaction.atomic():
        policy = _locked_quota_policy(organization)
        if URLAsset.objects.filter(organization=organization).exclude(status="deleted").count() >= policy.max_url_assets:
            raise QuotaExceeded("max_url_assets", "This organization has reached its URL asset limit.")


def ensure_can_create_monitor(organization: Organization) -> None:
    from monitoring.models import HealthMonitor

    with transaction.atomic():
        policy = _locked_quota_policy(organization)
        if HealthMonitor.objects.filter(organization=organization).count() >= policy.max_monitors:
            raise QuotaExceeded("max_monitors", "This organization has reached its monitor limit.")


def ensure_can_create_short_link(organization: Organization) -> None:
    from shortlinks.models import ShortLink

    with transaction.atomic():
        policy = _locked_quota_policy(organization)
        if ShortLink.objects.filter(organization=organization, status="active").count() >= policy.max_short_links:
            raise QuotaExceeded("max_short_links", "This organization has reached its short link limit.")


# Match FetchPolicy.max_response_bytes — pre-reserved so concurrent large downloads cannot overshoot.
FETCH_BYTE_RESERVE = 2_000_000


def ensure_daily_fetch_budget(organization: Organization, workspace: Workspace | None = None) -> None:
    """Atomically check and reserve one fetch (+ max response bytes) against the daily budget.

    Must be called before outbound I/O. On failure, callers should
    ``refund_fetch_reservation``; on success, ``settle_fetch_bytes``.
    """
    with transaction.atomic():
        policy = _locked_quota_policy(organization)
        if _usage_today(organization, "fetches") >= policy.max_daily_fetches:
            raise QuotaExceeded("max_daily_fetches", "This organization has reached its daily fetch limit.")
        bytes_used = _usage_today(organization, "bytes_fetched")
        bytes_reserved = _usage_today(organization, "bytes_reserved")
        if bytes_used + bytes_reserved + FETCH_BYTE_RESERVE > policy.max_daily_bytes:
            raise QuotaExceeded("max_daily_bytes", "This organization has reached its daily byte limit.")
        record_usage(organization, "fetches", 1, workspace)
        record_usage(organization, "bytes_reserved", FETCH_BYTE_RESERVE, workspace)


def refund_fetch_reservation(organization: Organization, workspace: Workspace | None = None) -> None:
    """Release a reserved fetch/bytes slot after a failed or policy-blocked attempt."""
    record_usage(organization, "fetches", -1, workspace)
    record_usage(organization, "bytes_reserved", -FETCH_BYTE_RESERVE, workspace)


def settle_fetch_bytes(
    organization: Organization, content_length: int | None, workspace: Workspace | None = None
) -> None:
    """Convert a byte reservation into actual usage after a successful fetch."""
    record_usage(organization, "bytes_reserved", -FETCH_BYTE_RESERVE, workspace)
    if content_length:
        record_usage(organization, "bytes_fetched", int(content_length), workspace)
