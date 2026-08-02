"""Domain services for urls."""

from django.db import IntegrityError, transaction

from organizations.models import TenantContext

from .models import URLAsset
from .normalization import normalize_url, public_id


def soft_delete_url_asset(ctx: TenantContext, asset: URLAsset, actor=None) -> URLAsset:
    """Tombstone an asset: it stops appearing in reads and stops counting against
    quota, but its snapshots/evidence survive for audit and retention.

    Hard erasure happens only at tenant level (organizations.services.delete_organization)
    or when the retention sweep expires the underlying snapshots. See docs/data-policy.md.
    """
    from audit.services import emit_event, record_audit

    asset.status = URLAsset.Status.DELETED
    asset.save(update_fields=["status", "updated_at"])
    record_audit(ctx.organization, "URLAssetDeleted", actor=actor, target_type="URLAsset", target_id=asset.id)
    emit_event(ctx.organization, "URLAssetDeleted", "URLAsset", asset.id,
               {"normalized_url": asset.normalized_url}, asset.workspace)
    return asset


def restore_url_asset(ctx: TenantContext, asset: URLAsset, actor=None) -> URLAsset:
    """Undo a soft delete."""
    from audit.services import record_audit
    from organizations.services import ensure_can_create_url_asset

    with transaction.atomic():
        ensure_can_create_url_asset(ctx.organization)
        asset.status = URLAsset.Status.ACTIVE
        asset.save(update_fields=["status", "updated_at"])
    record_audit(ctx.organization, "URLAssetRestored", actor=actor, target_type="URLAsset", target_id=asset.id)
    return asset


def get_or_create_url_asset(ctx: TenantContext, raw_url: str) -> tuple[URLAsset, bool]:
    normalized = normalize_url(raw_url)
    defaults = {
        "public_id": public_id(),
        "original_url": normalized.original_url,
        "scheme": normalized.scheme,
        "hostname": normalized.hostname,
        "registered_domain": normalized.registered_domain,
        "port": normalized.port,
        "path": normalized.path,
        "query_hash": normalized.query_hash,
        "created_by": ctx.actor if getattr(ctx.actor, "is_authenticated", False) else None,
    }
    try:
        with transaction.atomic():
            asset, created = URLAsset.objects.get_or_create(
                organization=ctx.organization,
                workspace=ctx.workspace,
                normalized_url=normalized.normalized_url,
                defaults=defaults,
            )
            if created:
                from audit.services import emit_event

                emit_event(ctx.organization, "URLAssetCreated", "URLAsset", asset.id,
                           {"normalized_url": asset.normalized_url}, ctx.workspace)
            return asset, created
    except IntegrityError:
        return (
            URLAsset.objects.get(
                organization=ctx.organization,
                workspace=ctx.workspace,
                normalized_url=normalized.normalized_url,
            ),
            False,
        )
