"""Domain services for fetching."""

from organizations.models import TenantContext
from organizations.services import (
    QuotaExceeded,
    ensure_daily_fetch_budget,
    refund_fetch_reservation,
    settle_fetch_bytes,
)
from urls.models import URLAsset

from .fetcher import Fetcher, FetchNetworkError, FetchPolicy, FetchPolicyError
from .models import FetchSnapshot

_NETWORK_CATEGORY_MAP = {
    "dns": FetchSnapshot.FailureCategory.DNS,
    "timeout": FetchSnapshot.FailureCategory.TIMEOUT,
    "tls_error": FetchSnapshot.FailureCategory.NETWORK,
    "network": FetchSnapshot.FailureCategory.NETWORK,
}

_REFUNDABLE_FAILURES = {
    FetchSnapshot.FailureCategory.POLICY_BLOCK,
    FetchSnapshot.FailureCategory.DNS,
    FetchSnapshot.FailureCategory.TIMEOUT,
    FetchSnapshot.FailureCategory.NETWORK,
}


def fetch_url_asset(ctx: TenantContext, url_asset: URLAsset, policy: FetchPolicy | None = None) -> FetchSnapshot:
    # Quota check + fetch reservation happens before any outbound request.
    try:
        ensure_daily_fetch_budget(ctx.organization, url_asset.workspace)
    except QuotaExceeded as exc:
        from audit.services import emit_event

        snapshot = FetchSnapshot.objects.create(
            organization=ctx.organization,
            workspace=url_asset.workspace,
            url_asset=url_asset,
            requested_url=url_asset.normalized_url,
            failure_category=FetchSnapshot.FailureCategory.POLICY_BLOCK,
            failure_detail=str(exc),
        )
        snapshot.fetched_body = b""
        emit_event(ctx.organization, "QuotaExceeded", "Organization", ctx.organization.id,
                   {"dimension": exc.dimension}, url_asset.workspace)
        return snapshot

    reserved = True
    fetcher = Fetcher()
    result = None
    failure_category = ""
    failure_detail = ""
    try:
        result = fetcher.fetch(url_asset.normalized_url, policy)
    except FetchPolicyError as exc:
        failure_category = FetchSnapshot.FailureCategory.POLICY_BLOCK
        failure_detail = str(exc)
    except FetchNetworkError as exc:
        failure_category = _NETWORK_CATEGORY_MAP.get(getattr(exc, "category", "network"), FetchSnapshot.FailureCategory.NETWORK)
        failure_detail = str(exc)

    if result is None:
        if reserved and failure_category in _REFUNDABLE_FAILURES:
            refund_fetch_reservation(ctx.organization, url_asset.workspace)
        snapshot = FetchSnapshot.objects.create(
            organization=ctx.organization,
            workspace=url_asset.workspace,
            url_asset=url_asset,
            requested_url=url_asset.normalized_url,
            failure_category=failure_category,
            failure_detail=failure_detail,
        )
        snapshot.fetched_body = b""
        return snapshot

    settle_fetch_bytes(ctx.organization, result.content_length, url_asset.workspace)
    snapshot = FetchSnapshot.objects.create(
        organization=ctx.organization,
        workspace=url_asset.workspace,
        url_asset=url_asset,
        requested_url=result.requested_url,
        final_url=result.final_url,
        status_code=result.status_code,
        response_headers=result.response_headers,
        body_preview=result.body_preview,
        content_type=result.content_type,
        content_length=result.content_length,
        body_hash=result.body_hash,
        redirect_chain=result.redirect_chain,
        dns_resolution=result.dns_resolution,
        resolved_ip_class=result.resolved_ip_class,
        timing=result.timing,
    )
    # Transient (not persisted): full body for immediate extraction by callers.
    snapshot.fetched_body = result.body
    return snapshot
