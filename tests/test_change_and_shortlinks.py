"""Tests for change and shortlinks."""

from audit.models import DomainEvent
from organizations.models import TenantContext
from redirects.services import _hop_risk_flags
from shortlinks.models import AbuseReport, ShortLink
from shortlinks.services import create_short_link, record_click, report_abuse
from urls.services import get_or_create_url_asset


def test_metadata_change_detection_emits_event(tenant):
    user, organization, workspace = tenant
    ctx = TenantContext(organization, workspace, user)
    asset, _ = get_or_create_url_asset(ctx, "https://example.com/")
    from metadata.services import extract_snapshots

    extract_snapshots(ctx, asset, "<html><head><title>One</title></head><body>a</body></html>")
    extract_snapshots(ctx, asset, "<html><head><title>Two</title></head><body>b</body></html>")
    assert DomainEvent.objects.filter(event_type="MetadataChanged", aggregate_id=str(asset.id)).exists()


def test_no_change_does_not_emit_metadata_changed(tenant):
    user, organization, workspace = tenant
    ctx = TenantContext(organization, workspace, user)
    asset, _ = get_or_create_url_asset(ctx, "https://example.com/")
    from metadata.services import extract_snapshots

    html = "<html><head><title>Same</title></head><body>same</body></html>"
    extract_snapshots(ctx, asset, html)
    extract_snapshots(ctx, asset, html)
    assert not DomainEvent.objects.filter(event_type="MetadataChanged").exists()


def test_click_limit_disables_link(tenant):
    user, organization, workspace = tenant
    asset, _ = get_or_create_url_asset(TenantContext(organization, workspace, user), "https://example.com/")
    link = create_short_link(TenantContext(organization, workspace, user), asset)
    link.max_clicks = 1
    link.save(update_fields=["max_clicks"])
    record_click(link.id, "Mozilla/5.0", "1.2.3.4", "")
    link.refresh_from_db()
    assert link.click_count == 1
    assert link.status == ShortLink.Status.EXPIRED


def test_bot_click_not_counted(tenant):
    user, organization, workspace = tenant
    asset, _ = get_or_create_url_asset(TenantContext(organization, workspace, user), "https://example.com/")
    link = create_short_link(TenantContext(organization, workspace, user), asset)
    record_click(link.id, "Slackbot-LinkExpanding 1.0", "1.2.3.4", "")
    link.refresh_from_db()
    assert link.click_count == 0


def test_abuse_report_persists(tenant):
    user, organization, workspace = tenant
    asset, _ = get_or_create_url_asset(TenantContext(organization, workspace, user), "https://example.com/")
    link = create_short_link(TenantContext(organization, workspace, user), asset)
    report = report_abuse(link.short_code, "phishing", "reporter@example.com")
    assert report is not None
    assert AbuseReport.objects.filter(short_link=link).count() == 1


def test_redirect_hop_flags():
    flags = _hop_risk_flags("https://a.example/", "http://b.example/?utm_source=x")
    assert "https_downgrade" in flags
    assert "cross_domain" in flags
    assert "tracking_params" in flags
