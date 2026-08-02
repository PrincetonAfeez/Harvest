"""Job tasks: enrich_url_asset success/cancel paths and monitor_check."""
from types import SimpleNamespace

import pytest
from django.utils import timezone

from jobs.models import JobRun
from jobs.tasks import enrich_url_asset, monitor_check
from monitoring.models import HealthMonitor
from organizations.models import TenantContext
from urls.services import get_or_create_url_asset


def _job(org, ws, asset, **kwargs):
    defaults = {
        "organization": org,
        "workspace": ws,
        "job_type": "url_enrichment",
        "target_type": "URLAsset",
        "target_id": str(asset.id),
        "status": JobRun.Status.QUEUED,
    }
    defaults.update(kwargs)
    return JobRun.objects.create(**defaults)


def _fake_fetch(body=b"<html></html>", content_type="text/html"):
    snap = SimpleNamespace(fetched_body=body, content_type=content_type)
    return snap


# ---------- enrich_url_asset ----------


@pytest.mark.django_db
def test_enrich_success_path(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/ok")
    job = _job(org, ws, asset)
    calls = {"fetch": 0, "extract": 0, "redirect": 0}

    monkeypatch.setattr(
        "jobs.tasks.fetch_url_asset",
        lambda ctx, a: (calls.__setitem__("fetch", calls["fetch"] + 1) or _fake_fetch()),
    )
    monkeypatch.setattr(
        "jobs.tasks.extract_snapshots",
        lambda *a, **k: calls.__setitem__("extract", calls["extract"] + 1),
    )
    monkeypatch.setattr(
        "jobs.tasks.run_redirect_trace",
        lambda *a, **k: calls.__setitem__("redirect", calls["redirect"] + 1),
    )

    enrich_url_asset.run(job.id, asset.id)
    job.refresh_from_db()
    assert job.status == JobRun.Status.SUCCEEDED
    assert job.finished_at is not None
    assert job.attempts >= 1
    assert calls["fetch"] == 1
    assert calls["extract"] == 1
    assert calls["redirect"] == 1


@pytest.mark.django_db
def test_enrich_skips_extract_when_empty_body(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/empty")
    job = _job(org, ws, asset)
    extracted = {"n": 0}

    monkeypatch.setattr("jobs.tasks.fetch_url_asset", lambda *a, **k: _fake_fetch(body=b""))
    monkeypatch.setattr("jobs.tasks.extract_snapshots", lambda *a, **k: extracted.__setitem__("n", 1))
    monkeypatch.setattr("jobs.tasks.run_redirect_trace", lambda *a, **k: None)

    enrich_url_asset.run(job.id, asset.id)
    job.refresh_from_db()
    assert job.status == JobRun.Status.SUCCEEDED
    assert extracted["n"] == 0


@pytest.mark.django_db
def test_enrich_canceled_is_noop(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/cancel")
    job = _job(org, ws, asset, status=JobRun.Status.CANCELED)
    called = {"n": 0}
    monkeypatch.setattr("jobs.tasks.fetch_url_asset", lambda *a, **k: called.__setitem__("n", 1))

    enrich_url_asset.run(job.id, asset.id)
    job.refresh_from_db()
    assert job.status == JobRun.Status.CANCELED
    assert called["n"] == 0


@pytest.mark.django_db
def test_enrich_succeeded_is_noop(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/done")
    job = _job(org, ws, asset, status=JobRun.Status.SUCCEEDED)
    called = {"n": 0}
    monkeypatch.setattr("jobs.tasks.fetch_url_asset", lambda *a, **k: called.__setitem__("n", 1))

    enrich_url_asset.run(job.id, asset.id)
    assert called["n"] == 0
    job.refresh_from_db()
    assert job.status == JobRun.Status.SUCCEEDED


@pytest.mark.django_db
def test_enrich_expired_is_noop(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/exp")
    job = _job(org, ws, asset, status=JobRun.Status.EXPIRED)
    called = {"n": 0}
    monkeypatch.setattr("jobs.tasks.fetch_url_asset", lambda *a, **k: called.__setitem__("n", 1))
    enrich_url_asset.run(job.id, asset.id)
    assert called["n"] == 0


@pytest.mark.django_db
def test_enrich_failed_terminal_is_noop(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/fail")
    job = _job(org, ws, asset, status=JobRun.Status.FAILED)
    called = {"n": 0}
    monkeypatch.setattr("jobs.tasks.fetch_url_asset", lambda *a, **k: called.__setitem__("n", 1))
    enrich_url_asset.run(job.id, asset.id)
    assert called["n"] == 0


@pytest.mark.django_db
def test_enrich_running_claimed_by_other_worker(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/race")
    job = _job(
        org,
        ws,
        asset,
        status=JobRun.Status.RUNNING,
        celery_task_id="other-worker-id",
    )
    called = {"n": 0}
    monkeypatch.setattr("jobs.tasks.fetch_url_asset", lambda *a, **k: called.__setitem__("n", 1))
    enrich_url_asset.run(job.id, asset.id)
    assert called["n"] == 0
    job.refresh_from_db()
    assert job.status == JobRun.Status.RUNNING


@pytest.mark.django_db
def test_enrich_failure_marks_retrying_or_failed(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/boom")
    job = _job(org, ws, asset)

    def boom(*a, **k):
        raise RuntimeError("network down")

    monkeypatch.setattr("jobs.tasks.fetch_url_asset", boom)
    import contextlib

    with contextlib.suppress(Exception):
        enrich_url_asset.apply(args=[job.id, asset.id], throw=True)
    job.refresh_from_db()
    assert job.status in {JobRun.Status.FAILED, JobRun.Status.RETRYING}


@pytest.mark.django_db
def test_enrich_decodes_string_body(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/str")
    job = _job(org, ws, asset)
    extracted = {"body": None}

    monkeypatch.setattr(
        "jobs.tasks.fetch_url_asset",
        lambda *a, **k: SimpleNamespace(fetched_body="<html>hi</html>", content_type="text/html"),
    )

    def capture(ctx, asset, body, content_type):
        extracted["body"] = body

    monkeypatch.setattr("jobs.tasks.extract_snapshots", capture)
    monkeypatch.setattr("jobs.tasks.run_redirect_trace", lambda *a, **k: None)
    enrich_url_asset.run(job.id, asset.id)
    assert extracted["body"] == "<html>hi</html>"
    job.refresh_from_db()
    assert job.status == JobRun.Status.SUCCEEDED


# ---------- monitor_check ----------


@pytest.mark.django_db
def test_monitor_check_delegates(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/mon")
    mon = HealthMonitor.objects.create(
        organization=org,
        workspace=ws,
        url_asset=asset,
        name="uptime",
        next_check_at=timezone.now(),
    )
    seen = {}

    def fake_run(monitor_id, scheduled_time_iso):
        seen["id"] = monitor_id
        seen["iso"] = scheduled_time_iso
        return SimpleNamespace(id=1)

    monkeypatch.setattr("jobs.tasks.run_monitor_check", fake_run)
    iso = timezone.now().isoformat()
    monitor_check.run(mon.id, iso)
    assert seen["id"] == mon.id
    assert seen["iso"] == iso


@pytest.mark.django_db
def test_monitor_check_task_invokes_service(tenant, monkeypatch):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://jobs.example/mon2")
    mon = HealthMonitor.objects.create(
        organization=org,
        workspace=ws,
        url_asset=asset,
        name="m2",
        next_check_at=timezone.now(),
        in_progress=True,
        in_progress_since=timezone.now(),
    )
    called = {"n": 0}

    def fake_run(monitor_id, scheduled_time_iso):
        called["n"] += 1
        # Mimic service releasing the lock.
        HealthMonitor.objects.filter(id=monitor_id).update(in_progress=False, in_progress_since=None)
        return SimpleNamespace(id=99)

    monkeypatch.setattr("jobs.tasks.run_monitor_check", fake_run)
    monitor_check.apply(args=[mon.id, timezone.now().isoformat()])
    assert called["n"] == 1
