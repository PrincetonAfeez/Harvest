"""Tests for reports."""

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.utils import timezone

from monitoring.models import HealthMonitor, MonitorCheck
from organizations.models import Organization, TenantContext, UsageLedger, Workspace
from reports.models import ReportRun, ScheduledReport
from reports.services import build_report, cadence_delta, run_report
from shortlinks.models import ClickEvent
from shortlinks.services import create_short_link
from urls.services import get_or_create_url_asset

LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


@pytest.fixture
def tenant(db):
    user = get_user_model().objects.create_user(username="owner", password="password")
    organization = Organization.objects.create(name="Acme", slug="acme")
    workspace = Workspace.objects.create(organization=organization, name="Main", slug="main")
    return user, organization, workspace


@pytest.fixture
def monitored(tenant):
    user, organization, workspace = tenant
    asset, _ = get_or_create_url_asset(TenantContext(organization, workspace, user), "https://example.com/")
    monitor = HealthMonitor.objects.create(
        organization=organization,
        workspace=workspace,
        url_asset=asset,
        name="Example",
        next_check_at=timezone.now(),
    )
    now = timezone.now()
    MonitorCheck.objects.create(
        organization=organization, workspace=workspace, monitor=monitor,
        scheduled_time=now - timezone.timedelta(hours=2), result=MonitorCheck.Result.UP,
    )
    MonitorCheck.objects.create(
        organization=organization, workspace=workspace, monitor=monitor,
        scheduled_time=now - timezone.timedelta(hours=1), result=MonitorCheck.Result.DOWN,
    )
    return user, organization, workspace, monitor, asset


def test_cadence_delta():
    assert cadence_delta("daily") == timezone.timedelta(days=1)
    assert cadence_delta("weekly") == timezone.timedelta(days=7)
    assert cadence_delta("monthly") == timezone.timedelta(days=30)


@override_settings(EMAIL_BACKEND=LOCMEM)
def test_run_report_delivers_and_records(monitored):
    _, organization, _, _, _ = monitored
    report = ScheduledReport.objects.create(
        organization=organization,
        name="Weekly uptime",
        report_type=ScheduledReport.ReportType.UPTIME,
        cadence=ScheduledReport.Cadence.WEEKLY,
        recipients="a@b.com",
        next_run_at=timezone.now(),
    )

    run = run_report(report)
    report.refresh_from_db()

    assert isinstance(run, ReportRun)
    assert run.delivered is True
    assert ReportRun.objects.filter(report=report, delivered=True).count() == 1
    assert len(mail.outbox) == 1
    assert "uptime" in mail.outbox[0].subject
    assert "a@b.com" in mail.outbox[0].to
    assert report.last_sent_at is not None
    assert report.next_run_at > run.period_end


@override_settings(EMAIL_BACKEND=LOCMEM)
def test_build_report_uptime_keys(monitored):
    _, organization, _, _, _ = monitored
    report = ScheduledReport.objects.create(
        organization=organization, name="U", report_type=ScheduledReport.ReportType.UPTIME,
        cadence=ScheduledReport.Cadence.WEEKLY, recipients="a@b.com", next_run_at=timezone.now(),
    )
    payload = build_report(report)
    assert set(["report_type", "cadence", "period_start", "period_end", "monitors", "incidents_opened"]) <= set(payload)
    assert payload["report_type"] == "uptime"
    # One UP + one DOWN check => 50% uptime for the single monitor.
    assert len(payload["monitors"]) == 1
    assert payload["monitors"][0]["uptime_pct"] == 50.0


@override_settings(EMAIL_BACKEND=LOCMEM)
def test_build_report_usage_keys(tenant):
    _, organization, workspace = tenant
    UsageLedger.objects.create(organization=organization, workspace=workspace, metric="urls_submitted", quantity=5)
    UsageLedger.objects.create(organization=organization, workspace=workspace, metric="short_links", quantity=3)
    report = ScheduledReport.objects.create(
        organization=organization, name="Usage", report_type=ScheduledReport.ReportType.USAGE,
        cadence=ScheduledReport.Cadence.WEEKLY, recipients="a@b.com", next_run_at=timezone.now(),
    )
    payload = build_report(report)
    assert "metrics" in payload
    assert payload["metrics"]["urls_submitted"] == 5
    assert payload["metrics"]["short_links"] == 3


@override_settings(EMAIL_BACKEND=LOCMEM)
def test_build_report_links_keys(tenant):
    user, organization, workspace = tenant
    asset, _ = get_or_create_url_asset(TenantContext(organization, workspace, user), "https://example.org/")
    link = create_short_link(TenantContext(organization, workspace, user), asset)
    ClickEvent.objects.create(short_link=link, organization=organization, is_bot=False)
    ClickEvent.objects.create(short_link=link, organization=organization, is_bot=False)
    ClickEvent.objects.create(short_link=link, organization=organization, is_bot=True)  # excluded
    report = ScheduledReport.objects.create(
        organization=organization, name="Links", report_type=ScheduledReport.ReportType.LINKS,
        cadence=ScheduledReport.Cadence.WEEKLY, recipients="a@b.com", next_run_at=timezone.now(),
    )
    payload = build_report(report)
    assert set(["total_clicks", "top_links"]) <= set(payload)
    assert payload["total_clicks"] == 2
    assert payload["top_links"][0]["clicks"] == 2
