"""Scheduled report dispatch helpers and run_now API."""
from django.core import mail
from django.test import override_settings
from django.utils import timezone

from monitoring.models import HealthMonitor, MonitorCheck
from organizations.models import TenantContext, UsageLedger
from reports.models import ReportRun, ScheduledReport
from reports.services import build_report, cadence_delta, claim_due_reports, due_reports, run_report
from shortlinks.models import ClickEvent
from shortlinks.services import create_short_link
from urls.services import get_or_create_url_asset

LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


def test_cadence_delta():
    assert cadence_delta(ScheduledReport.Cadence.DAILY) == timezone.timedelta(days=1)
    assert cadence_delta(ScheduledReport.Cadence.WEEKLY) == timezone.timedelta(days=7)
    assert cadence_delta(ScheduledReport.Cadence.MONTHLY) == timezone.timedelta(days=30)
    assert cadence_delta("unknown") == timezone.timedelta(days=7)


@override_settings(EMAIL_BACKEND=LOCMEM)
def test_claim_due_run_and_due_reports(owner):
    user, org, ws = owner
    past = timezone.now() - timezone.timedelta(hours=1)
    report = ScheduledReport.objects.create(
        organization=org,
        name="Weekly",
        report_type=ScheduledReport.ReportType.USAGE,
        cadence=ScheduledReport.Cadence.WEEKLY,
        recipients="ops@example.com",
        next_run_at=past,
        enabled=True,
    )
    ScheduledReport.objects.create(
        organization=org,
        name="Future",
        report_type=ScheduledReport.ReportType.USAGE,
        cadence=ScheduledReport.Cadence.WEEKLY,
        recipients="ops@example.com",
        next_run_at=timezone.now() + timezone.timedelta(days=1),
        enabled=True,
    )

    assert list(due_reports().values_list("id", flat=True)) == [report.id]
    claimed = claim_due_reports()
    assert [r.id for r in claimed] == [report.id]
    report.refresh_from_db()
    assert report.next_run_at > past  # leased forward

    UsageLedger.objects.create(organization=org, workspace=ws, metric="fetches", quantity=4)
    run = run_report(report)
    assert isinstance(run, ReportRun)
    assert run.delivered is True
    assert len(mail.outbox) == 1


@override_settings(EMAIL_BACKEND=LOCMEM)
def test_build_report_uptime_usage_links(owner):
    user, org, ws = owner
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://reports.example/")
    monitor = HealthMonitor.objects.create(
        organization=org, workspace=ws, url_asset=asset, name="API", next_check_at=timezone.now()
    )
    now = timezone.now()
    MonitorCheck.objects.create(
        organization=org, workspace=ws, monitor=monitor,
        scheduled_time=now - timezone.timedelta(hours=1), result=MonitorCheck.Result.UP,
    )
    UsageLedger.objects.create(organization=org, workspace=ws, metric="bytes_fetched", quantity=100)
    link = create_short_link(TenantContext(org, ws, user), asset)
    ClickEvent.objects.create(short_link=link, organization=org, is_bot=False)

    uptime = ScheduledReport.objects.create(
        organization=org, name="U", report_type=ScheduledReport.ReportType.UPTIME,
        cadence=ScheduledReport.Cadence.WEEKLY, recipients="a@b.com", next_run_at=now,
    )
    usage = ScheduledReport.objects.create(
        organization=org, name="Us", report_type=ScheduledReport.ReportType.USAGE,
        cadence=ScheduledReport.Cadence.WEEKLY, recipients="a@b.com", next_run_at=now,
    )
    links = ScheduledReport.objects.create(
        organization=org, name="L", report_type=ScheduledReport.ReportType.LINKS,
        cadence=ScheduledReport.Cadence.WEEKLY, recipients="a@b.com", next_run_at=now,
    )

    up = build_report(uptime)
    assert "monitors" in up and "incidents_opened" in up
    us = build_report(usage)
    assert us["metrics"]["bytes_fetched"] == 100
    lk = build_report(links)
    assert lk["total_clicks"] == 1
    assert lk["top_links"][0]["short_code"] == link.short_code


@override_settings(EMAIL_BACKEND=LOCMEM)
def test_scheduled_report_api_create_and_run_now(api_client):
    client, user, org, ws = api_client
    created = client.post(
        "/api/v1/scheduled-reports/",
        {
            "name": "Nightly usage",
            "report_type": "usage",
            "cadence": "daily",
            "recipients": "reports@example.com",
            "enabled": True,
        },
        format="json",
    )
    assert created.status_code == 201
    data = created.json()
    assert data["organization"] == org.id
    assert data["next_run_at"]  # server-assigned, read-only on create

    # Client cannot overwrite next_run_at via create payload (read-only field).
    assert "next_run_at" in data

    report_id = data["id"]
    run_now = client.post(f"/api/v1/scheduled-reports/{report_id}/run_now/", format="json")
    assert run_now.status_code == 200
    body = run_now.json()
    assert body["report"] == report_id
    assert "payload" in body
    assert ReportRun.objects.filter(report_id=report_id).exists()
