"""HTTP views for web."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from alerts.models import AlertRule
from feeds.models import FeedSubscription
from jobs.models import JobRun
from jobs.tasks import enrich_url_asset
from monitoring.models import HealthMonitor, Incident
from organizations.models import TenantContext, UsageLedger
from organizations.services import (
    QuotaExceeded,
    ensure_can_create_url_asset,
    record_usage,
    require_mutation_role,
    workspace_for_user,
)
from shortlinks.models import ShortLink
from sitemaps.models import SitemapSubscription
from urls.models import URLAsset
from urls.services import get_or_create_url_asset

from .forms import URLSubmitForm
from .org import organizations_for_user, resolve_web_organization, set_web_organization


def _web_ctx(request, organization, **extra):
    ctx = {
        "organization": organization,
        "organizations": organizations_for_user(request.user),
        **extra,
    }
    return ctx


@login_required
@require_POST
def switch_organization(request):
    from django.http import HttpResponseBadRequest
    from django.utils.http import url_has_allowed_host_and_scheme

    from django.core.exceptions import PermissionDenied

    org_id = request.POST.get("organization_id") or request.GET.get("organization_id")
    try:
        set_web_organization(request, int(org_id))
    except (TypeError, ValueError):
        return HttpResponseBadRequest("Invalid organization_id.")
    except PermissionDenied:
        return HttpResponseBadRequest("No access to that organization.")
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    # Reject protocol-relative (//evil) and off-site redirects.
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect("web-dashboard")


@login_required
def dashboard(request):
    organization = resolve_web_organization(request)
    assets = URLAsset.objects.filter(organization=organization).order_by("-created_at")[:25]
    jobs = JobRun.objects.filter(organization=organization).order_by("-created_at")[:10]
    return render(
        request,
        "web/dashboard.html",
        _web_ctx(request, organization, assets=assets, jobs=jobs, form=URLSubmitForm()),
    )


@login_required
def submit_url(request):
    form = URLSubmitForm(request.POST or None)
    organization = resolve_web_organization(request)
    workspace = workspace_for_user(request.user, organization=organization)
    require_mutation_role(request.user, organization)
    if form.is_valid():
        ctx = TenantContext(organization, workspace, request.user)
        try:
            with transaction.atomic():
                ensure_can_create_url_asset(organization)
                asset, created = get_or_create_url_asset(ctx, form.cleaned_data["url"])
        except (QuotaExceeded, ValidationError) as exc:
            form.add_error(None, str(exc) if isinstance(exc, QuotaExceeded) else "; ".join(exc.messages))
        else:
            if created:
                record_usage(organization, "urls_submitted", 1, workspace)
            job = JobRun.objects.create(
                organization=organization,
                workspace=workspace,
                job_type="url_enrichment",
                target_type="URLAsset",
                target_id=str(asset.id),
            )
            transaction.on_commit(lambda: enrich_url_asset.delay(job.id, asset.id))
            if request.htmx:
                assets = URLAsset.objects.filter(organization=organization).order_by("-created_at")[:25]
                return render(request, "web/partials/asset_table.html", {"assets": assets})
            return redirect("web-dashboard")
    assets = URLAsset.objects.filter(organization=organization).order_by("-created_at")[:25]
    return render(
        request,
        "web/dashboard.html",
        _web_ctx(request, organization, assets=assets, jobs=[], form=form),
    )


@login_required
def asset_detail(request, public_id: str):
    organization = resolve_web_organization(request)
    asset = get_object_or_404(URLAsset, organization=organization, public_id=public_id)
    return render(request, "web/asset_detail.html", _web_ctx(request, organization, asset=asset))


@login_required
def job_panel(request):
    organization = resolve_web_organization(request)
    jobs = JobRun.objects.filter(organization=organization).order_by("-created_at")[:10]
    return render(request, "web/partials/job_panel.html", {"jobs": jobs})


@login_required
def incidents_inbox(request):
    organization = resolve_web_organization(request)
    incidents = (
        Incident.objects.filter(organization=organization).select_related("monitor").order_by("-created_at")[:50]
    )
    return render(request, "web/incidents.html", _web_ctx(request, organization, incidents=incidents))


@login_required
@require_POST
def acknowledge_incident(request, incident_id: int):
    organization = resolve_web_organization(request)
    require_mutation_role(request.user, organization)
    incident = get_object_or_404(Incident, id=incident_id, organization=organization)
    incident.status = Incident.Status.ACKNOWLEDGED
    incident.acknowledged_at = timezone.now()
    incident.save(update_fields=["status", "acknowledged_at", "updated_at"])
    return redirect("web-incidents")


@login_required
def monitors_list(request):
    organization = resolve_web_organization(request)
    monitors = (
        HealthMonitor.objects.filter(organization=organization).select_related("url_asset").order_by("-created_at")[:50]
    )
    return render(request, "web/monitors.html", _web_ctx(request, organization, monitors=monitors))


@login_required
@require_POST
def toggle_monitor(request, monitor_id: int):
    organization = resolve_web_organization(request)
    require_mutation_role(request.user, organization)
    monitor = get_object_or_404(HealthMonitor, id=monitor_id, organization=organization)
    monitor.status = (
        HealthMonitor.Status.PAUSED
        if monitor.status == HealthMonitor.Status.ACTIVE
        else HealthMonitor.Status.ACTIVE
    )
    monitor.save(update_fields=["status", "updated_at"])
    return redirect("web-monitors")


@login_required
def shortlinks_list(request):
    organization = resolve_web_organization(request)
    links = ShortLink.objects.filter(organization=organization).order_by("-created_at")[:50]
    return render(request, "web/shortlinks.html", _web_ctx(request, organization, links=links))


@login_required
@require_POST
def disable_shortlink(request, link_id: int):
    organization = resolve_web_organization(request)
    require_mutation_role(request.user, organization)
    link = get_object_or_404(ShortLink, id=link_id, organization=organization)
    link.status = ShortLink.Status.DISABLED
    link.save(update_fields=["status", "updated_at"])  # signal invalidates the cache
    return redirect("web-shortlinks")


@login_required
def feeds_list(request):
    organization = resolve_web_organization(request)
    feeds = FeedSubscription.objects.filter(organization=organization).select_related("url_asset").order_by("-created_at")[:50]
    sitemaps = SitemapSubscription.objects.filter(organization=organization).select_related("url_asset").order_by("-created_at")[:50]
    return render(request, "web/watchers.html", _web_ctx(request, organization, feeds=feeds, sitemaps=sitemaps))


@login_required
def alerts_list(request):
    organization = resolve_web_organization(request)
    rules = AlertRule.objects.filter(organization=organization).order_by("-created_at")[:50]
    return render(request, "web/alerts.html", _web_ctx(request, organization, rules=rules))


@login_required
def usage_dashboard(request):
    organization = resolve_web_organization(request)
    today = timezone.localdate()
    usage = UsageLedger.objects.filter(organization=organization, occurred_on=today).order_by("metric")
    return render(request, "web/usage.html", _web_ctx(request, organization, usage=usage, today=today))
