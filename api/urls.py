"""URL routing for api."""

from django.urls import include, path
from rest_framework.routers import DefaultRouter

from accounts.api import (
    OnboardingView,
    ResendVerificationView,
    ScimUsersView,
    SignupView,
    SSOLoginView,
    VerifyEmailView,
)
from alerts.api import NotificationChannelViewSet
from analytics.api import AnalyticsViewSet, ClickRollupViewSet
from audit.api import AuditEventViewSet, SiemStreamViewSet
from billing.api import InvoiceViewSet, PlanViewSet, SubscriptionViewSet
from customdomains.api import CustomDomainViewSet
from heartbeats.api import HeartbeatViewSet
from oncall.api import (
    EscalationPolicyViewSet,
    EscalationStepViewSet,
    MaintenanceWindowViewSet,
    OnCallMemberViewSet,
    OnCallScheduleViewSet,
)
from organizations.api import OrganizationViewSet
from reports.api import ReportRunViewSet, ScheduledReportViewSet
from shortlinks.api import LinkVariantViewSet
from statuspages.api import StatusPageComponentViewSet, StatusPageViewSet
from urls.api import CollectionViewSet, TagViewSet

from .views import (
    AlertDeliveryViewSet,
    AlertRuleViewSet,
    ContentSnapshotViewSet,
    FeedItemViewSet,
    FeedSubscriptionViewSet,
    HealthMonitorViewSet,
    IncidentViewSet,
    InvitationViewSet,
    JobRunViewSet,
    MetadataSnapshotViewSet,
    MonitorCheckViewSet,
    RedirectTraceViewSet,
    ShortLinkViewSet,
    SitemapSubscriptionViewSet,
    SitemapURLSnapshotViewSet,
    URLAssetViewSet,
)

router = DefaultRouter()
# Core
router.register("url-assets", URLAssetViewSet, basename="url-assets")
router.register("metadata", MetadataSnapshotViewSet, basename="metadata")
router.register("content-snapshots", ContentSnapshotViewSet, basename="content-snapshots")
router.register("redirect-traces", RedirectTraceViewSet, basename="redirect-traces")
router.register("monitors", HealthMonitorViewSet, basename="monitors")
router.register("monitor-checks", MonitorCheckViewSet, basename="monitor-checks")
router.register("incidents", IncidentViewSet, basename="incidents")
router.register("short-links", ShortLinkViewSet, basename="short-links")
router.register("link-variants", LinkVariantViewSet, basename="link-variants")
router.register("feeds", FeedSubscriptionViewSet, basename="feeds")
router.register("feed-items", FeedItemViewSet, basename="feed-items")
router.register("sitemaps", SitemapSubscriptionViewSet, basename="sitemaps")
router.register("sitemap-urls", SitemapURLSnapshotViewSet, basename="sitemap-urls")
router.register("jobs", JobRunViewSet, basename="jobs")
router.register("alerts", AlertRuleViewSet, basename="alerts")
router.register("alert-deliveries", AlertDeliveryViewSet, basename="alert-deliveries")
router.register("notification-channels", NotificationChannelViewSet, basename="notification-channels")
router.register("invitations", InvitationViewSet, basename="invitations")
router.register("tags", TagViewSet, basename="tags")
router.register("collections", CollectionViewSet, basename="collections")
# Billing
router.register("plans", PlanViewSet, basename="plans")
router.register("subscription", SubscriptionViewSet, basename="subscription")
router.register("invoices", InvoiceViewSet, basename="invoices")
# Monitoring depth
router.register("heartbeats", HeartbeatViewSet, basename="heartbeats")
router.register("maintenance-windows", MaintenanceWindowViewSet, basename="maintenance-windows")
router.register("oncall-schedules", OnCallScheduleViewSet, basename="oncall-schedules")
router.register("oncall-members", OnCallMemberViewSet, basename="oncall-members")
router.register("escalation-policies", EscalationPolicyViewSet, basename="escalation-policies")
router.register("escalation-steps", EscalationStepViewSet, basename="escalation-steps")
# Status / analytics / domains / reports
router.register("status-pages", StatusPageViewSet, basename="status-pages")
router.register("status-page-components", StatusPageComponentViewSet, basename="status-page-components")
router.register("analytics", AnalyticsViewSet, basename="analytics")
router.register("click-rollups", ClickRollupViewSet, basename="click-rollups")
router.register("custom-domains", CustomDomainViewSet, basename="custom-domains")
router.register("scheduled-reports", ScheduledReportViewSet, basename="scheduled-reports")
router.register("report-runs", ReportRunViewSet, basename="report-runs")
# Enterprise
router.register("organization", OrganizationViewSet, basename="organization")
router.register("audit-events", AuditEventViewSet, basename="audit-events")
router.register("siem-streams", SiemStreamViewSet, basename="siem-streams")

urlpatterns = [
    path("auth/signup/", SignupView.as_view(), name="auth-signup"),
    path("auth/verify-email/", VerifyEmailView.as_view(), name="auth-verify-email"),
    path("auth/resend-verification/", ResendVerificationView.as_view(), name="auth-resend-verification"),
    path("auth/onboarding/", OnboardingView.as_view(), name="auth-onboarding"),
    path("auth/sso/login/", SSOLoginView.as_view(), name="auth-sso-login"),
    path("scim/v2/Users/", ScimUsersView.as_view(), name="scim-users"),
    path("", include(router.urls)),
]
