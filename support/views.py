"""HTTP views for support."""

from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_POST

from audit.models import AuditEvent
from audit.services import record_audit
from fetching.models import FetchSnapshot
from jobs.models import JobRun
from jobs.tasks import enrich_url_asset
from monitoring.models import HealthMonitor
from organizations.models import Organization
from shortlinks.models import ShortLink
from shortlinks.services import takedown_link


@staff_member_required
def console(request):
    return render(
        request,
        "support/console.html",
        {
            "organizations": Organization.objects.order_by("name")[:50],
            "jobs": JobRun.objects.order_by("-created_at")[:25],
            "fetches": FetchSnapshot.objects.order_by("-created_at")[:25],
            "monitors": HealthMonitor.objects.select_related("organization").order_by("-created_at")[:25],
            "audits": AuditEvent.objects.select_related("actor").order_by("-created_at")[:25],
        },
    )


def _reason(request) -> str:
    reason = request.POST.get("reason", "").strip()
    return reason


@staff_member_required
@require_POST
def pause_monitor(request, monitor_id: int):
    reason = _reason(request)
    if not reason:
        return HttpResponseBadRequest("A reason is required.")
    monitor = get_object_or_404(HealthMonitor, id=monitor_id)
    monitor.status = HealthMonitor.Status.PAUSED
    monitor.save(update_fields=["status", "updated_at"])
    record_audit(monitor.organization, "SupportPausedMonitor", actor=request.user, reason=reason,
                 target_type="HealthMonitor", target_id=monitor.id)
    return JsonResponse({"status": "paused", "monitor": monitor.id})


@staff_member_required
@require_POST
def resume_monitor(request, monitor_id: int):
    reason = _reason(request)
    if not reason:
        return HttpResponseBadRequest("A reason is required.")
    monitor = get_object_or_404(HealthMonitor, id=monitor_id)
    monitor.status = HealthMonitor.Status.ACTIVE
    monitor.save(update_fields=["status", "updated_at"])
    record_audit(monitor.organization, "SupportResumedMonitor", actor=request.user, reason=reason,
                 target_type="HealthMonitor", target_id=monitor.id)
    return JsonResponse({"status": "active", "monitor": monitor.id})


@staff_member_required
@require_POST
def retry_job(request, job_id: int):
    from django.db import transaction

    reason = _reason(request)
    if not reason:
        return HttpResponseBadRequest("A reason is required.")
    with transaction.atomic():
        job = JobRun.objects.select_for_update().filter(id=job_id).first()
        if job is None:
            return HttpResponseBadRequest("Unknown job.")
        if job.status != JobRun.Status.FAILED:
            return HttpResponseBadRequest("Only failed jobs can be retried.")
        if job.job_type != "url_enrichment" or not job.target_id:
            return HttpResponseBadRequest("Only failed url_enrichment jobs can be retried from this console.")
        updated = JobRun.objects.filter(id=job.id, status=JobRun.Status.FAILED).update(
            status=JobRun.Status.QUEUED, error=""
        )
        if not updated:
            return HttpResponseBadRequest("Only failed jobs can be retried.")
        target_id = int(job.target_id)
        org = job.organization
        jid = job.id
    enrich_url_asset.delay(jid, target_id)
    record_audit(org, "SupportRetriedJob", actor=request.user, reason=reason,
                 target_type="JobRun", target_id=jid)
    return JsonResponse({"status": "queued", "job": jid})


@staff_member_required
@require_POST
def suspend_organization(request, organization_id: int):
    reason = _reason(request)
    if not reason:
        return HttpResponseBadRequest("A reason is required.")
    organization = get_object_or_404(Organization, id=organization_id)
    organization.is_suspended = True
    organization.save(update_fields=["is_suspended", "updated_at"])
    record_audit(organization, "SupportSuspendedOrganization", actor=request.user, reason=reason,
                 target_type="Organization", target_id=organization.id)
    return JsonResponse({"status": "suspended", "organization": organization.id})


@staff_member_required
@require_POST
def unsuspend_organization(request, organization_id: int):
    reason = _reason(request)
    if not reason:
        return HttpResponseBadRequest("A reason is required.")
    organization = get_object_or_404(Organization, id=organization_id)
    organization.is_suspended = False
    organization.save(update_fields=["is_suspended", "updated_at"])
    record_audit(organization, "SupportUnsuspendedOrganization", actor=request.user, reason=reason,
                 target_type="Organization", target_id=organization.id)
    return JsonResponse({"status": "active", "organization": organization.id})


@staff_member_required
@require_POST
def takedown_short_link(request, link_id: int):
    reason = _reason(request)
    if not reason:
        return HttpResponseBadRequest("A reason is required.")
    link = get_object_or_404(ShortLink, id=link_id)
    takedown_link(link)
    record_audit(link.organization, "SupportTakedownShortLink", actor=request.user, reason=reason,
                 target_type="ShortLink", target_id=link.id)
    return JsonResponse({"status": "disabled", "link": link.id})
