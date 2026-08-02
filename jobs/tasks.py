"""Celery tasks for jobs."""

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from fetching.services import fetch_url_asset
from jobs.models import JobRun
from metadata.services import extract_snapshots
from monitoring.services import run_monitor_check
from organizations.models import TenantContext
from redirects.services import run_redirect_trace
from urls.models import URLAsset


def _decode_body(snapshot) -> str:
    body = getattr(snapshot, "fetched_body", b"")
    if isinstance(body, bytes):
        return body.decode("utf-8", errors="replace")
    return body or ""


@shared_task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
def enrich_url_asset(self, job_run_id: int, url_asset_id: int) -> None:
    with transaction.atomic():
        job = JobRun.objects.select_for_update().get(id=job_run_id)
        terminal = {
            JobRun.Status.SUCCEEDED,
            JobRun.Status.FAILED,
            JobRun.Status.CANCELED,
            JobRun.Status.EXPIRED,
        }
        if job.status in terminal:
            return
        if job.status == JobRun.Status.RUNNING and job.celery_task_id and job.celery_task_id != (self.request.id or ""):
            # Another worker already claimed this job.
            return
        if job.status not in {JobRun.Status.QUEUED, JobRun.Status.RETRYING, JobRun.Status.RUNNING}:
            return
        job.status = JobRun.Status.RUNNING
        job.attempts += 1
        job.celery_task_id = self.request.id or ""
        job.started_at = job.started_at or timezone.now()
        job.last_heartbeat_at = timezone.now()
        job.save(update_fields=["status", "attempts", "celery_task_id", "started_at", "last_heartbeat_at", "updated_at"])
    try:
        asset = URLAsset.objects.select_related("organization", "workspace").get(id=url_asset_id)
        ctx = TenantContext(asset.organization, asset.workspace)
        fetch = fetch_url_asset(ctx, asset)
        body = _decode_body(fetch)
        if body:
            extract_snapshots(ctx, asset, body, fetch.content_type)
        run_redirect_trace(ctx, asset)
    except Exception as exc:
        job.refresh_from_db(fields=["attempts"])
        if self.request.retries >= self.max_retries:
            job.status = JobRun.Status.FAILED
            job.error = str(exc)[:4000]
            job.failure_category = exc.__class__.__name__
            job.user_safe_message = "Enrichment failed after retries."
            job.finished_at = timezone.now()
            job.save(update_fields=["status", "error", "failure_category", "user_safe_message", "finished_at", "updated_at"])
        else:
            job.status = JobRun.Status.RETRYING
            job.save(update_fields=["status", "updated_at"])
        raise
    job.status = JobRun.Status.SUCCEEDED
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "finished_at", "updated_at"])


@shared_task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})
def monitor_check(self, monitor_id: int, scheduled_time_iso: str) -> None:
    run_monitor_check(monitor_id, scheduled_time_iso)
