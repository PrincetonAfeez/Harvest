"""Domain services for redirects."""

from urllib.parse import parse_qs, urlsplit

from fetching.fetcher import Fetcher, FetchNetworkError, FetchPolicy, FetchPolicyError
from organizations.models import TenantContext
from urls.models import URLAsset
from urls.normalization import registered_domain_for

from .models import RedirectHop, RedirectTrace

EXCESSIVE_HOP_THRESHOLD = 5
TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "gclid", "fbclid", "mc_eid"}


def _hop_risk_flags(source_url: str, target_url: str) -> list[str]:
    flags = []
    src = urlsplit(source_url)
    dst = urlsplit(target_url)
    if src.scheme == "https" and dst.scheme == "http":
        flags.append("https_downgrade")
    if src.scheme == "http" and dst.scheme == "https":
        flags.append("https_upgrade")
    if registered_domain_for(src.hostname or "") != registered_domain_for(dst.hostname or ""):
        flags.append("cross_domain")
    if TRACKING_PARAMS.intersection(parse_qs(dst.query).keys()):
        flags.append("tracking_params")
    return flags


def run_redirect_trace(ctx: TenantContext, url_asset: URLAsset) -> RedirectTrace:
    result = None
    status = RedirectTrace.Status.COMPLETED
    try:
        result = Fetcher().fetch(url_asset.normalized_url, FetchPolicy(fetch_body=False))
    except FetchPolicyError as exc:
        message = str(exc).lower()
        if "hop limit" in message:
            status = RedirectTrace.Status.LOOP
        else:
            status = RedirectTrace.Status.BLOCKED
    except FetchNetworkError as exc:
        status = RedirectTrace.Status.TIMEOUT if getattr(exc, "category", "") == "timeout" else RedirectTrace.Status.FAILED

    hop_count = len(result.redirect_chain) if result else 0
    # Detect a genuine loop even below the hop cap (a URL repeats in the chain).
    if result:
        visited = [url_asset.normalized_url]
        for hop in result.redirect_chain:
            if hop["target_url"] in visited:
                status = RedirectTrace.Status.LOOP
                break
            visited.append(hop["target_url"])

    trace = RedirectTrace.objects.create(
        organization=ctx.organization,
        workspace=url_asset.workspace,
        url_asset=url_asset,
        requested_url=url_asset.normalized_url,
        final_url=result.final_url if result else "",
        status=status,
        hop_count=hop_count,
        total_duration=result.timing.get("total", 0) if result else 0,
    )
    if result:
        for index, hop in enumerate(result.redirect_chain, start=1):
            parts = urlsplit(hop["target_url"])
            flags = _hop_risk_flags(hop["source_url"], hop["target_url"])
            if hop_count > EXCESSIVE_HOP_THRESHOLD:
                flags.append("excessive_hops")
            RedirectHop.objects.create(
                trace=trace,
                sequence_number=index,
                source_url=hop["source_url"],
                status_code=hop["status_code"],
                location=hop["location"],
                resolved_target_url=hop["target_url"],
                hostname=parts.hostname or "",
                domain=registered_domain_for(parts.hostname or ""),
                risk_flags=flags,
            )
    from audit.services import emit_event

    emit_event(ctx.organization, "RedirectTraceCompleted", "URLAsset", url_asset.id,
               {"status": status, "hops": hop_count}, url_asset.workspace)
    return trace
