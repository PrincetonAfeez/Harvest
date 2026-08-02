"""DRF serializers for API payloads."""

from rest_framework import serializers

from alerts.models import AlertDelivery, AlertRule
from feeds.models import FeedItem, FeedSubscription
from jobs.models import JobRun
from metadata.models import ContentSnapshot, MetadataSnapshot
from monitoring.models import HealthMonitor, Incident, MonitorCheck
from redirects.models import RedirectTrace
from shortlinks.models import ShortLink
from sitemaps.models import SitemapSubscription, SitemapURLSnapshot
from urls.models import URLAsset

from .tenancy import request_organization

# Relational fields that must be constrained to the caller's organization.
_TENANT_SCOPED_FIELDS = {"workspace", "url_asset", "monitor", "subscription", "rule", "channel"}


class TenantScopedSerializer(serializers.ModelSerializer):
    """Restrict relational field querysets to rows owned by the request organization."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is None:
            return
        try:
            organization = request_organization(request)
        except Exception:
            return
        for name, field in self.fields.items():
            if name not in _TENANT_SCOPED_FIELDS:
                continue
            if not isinstance(field, serializers.PrimaryKeyRelatedField):
                continue
            if getattr(field, "queryset", None) is None:
                continue  # read-only relational field has no queryset to scope
            model = field.queryset.model
            if any(f.name == "organization" for f in model._meta.fields):
                field.queryset = field.queryset.filter(organization=organization)
            elif model is not None and hasattr(model, "subscription"):
                field.queryset = field.queryset.filter(subscription__organization=organization)


class URLAssetSerializer(TenantScopedSerializer):
    class Meta:
        model = URLAsset
        fields = [
            "id",
            "public_id",
            "workspace",
            "original_url",
            "normalized_url",
            "canonical_url",
            "scheme",
            "hostname",
            "registered_domain",
            "status",
            "risk_flags",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "public_id", "normalized_url", "scheme", "hostname", "registered_domain", "risk_flags"]


class MetadataSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = MetadataSnapshot
        fields = "__all__"


class ContentSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContentSnapshot
        fields = "__all__"


class RedirectTraceSerializer(serializers.ModelSerializer):
    class Meta:
        model = RedirectTrace
        fields = "__all__"


class HealthMonitorSerializer(TenantScopedSerializer):
    class Meta:
        model = HealthMonitor
        fields = "__all__"
        read_only_fields = [
            "organization",
            "workspace",
            "next_check_at",
            "in_progress",
            "in_progress_since",
            "consecutive_failures",
            "consecutive_successes",
            "last_status_code",
            "last_failure_category",
        ]


class MonitorCheckSerializer(serializers.ModelSerializer):
    class Meta:
        model = MonitorCheck
        fields = "__all__"


class IncidentSerializer(TenantScopedSerializer):
    class Meta:
        model = Incident
        fields = "__all__"


class ShortLinkSerializer(TenantScopedSerializer):
    # Write-only: destination changes must go through screening (see ShortLinkViewSet).
    destination_url = serializers.CharField(write_only=True, required=False, allow_blank=False)

    class Meta:
        model = ShortLink
        fields = [
            "id",
            "organization",
            "workspace",
            "url_asset",
            "short_code",
            "custom_alias",
            "destination_url_snapshot",
            "destination_url",
            "redirect_status",
            "status",
            "screening_status",
            "require_interstitial",
            "max_clicks",
            "click_count",
            "expires_at",
            "has_variants",
            "created_by",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "organization",
            "workspace",
            "url_asset",
            "short_code",
            "custom_alias",
            "destination_url_snapshot",
            "status",
            "screening_status",
            "require_interstitial",
            "click_count",
            "has_variants",
            "created_by",
            "created_at",
            "updated_at",
        ]


class FeedSubscriptionSerializer(TenantScopedSerializer):
    class Meta:
        model = FeedSubscription
        fields = "__all__"
        read_only_fields = [
            "organization",
            "workspace",
            "next_poll_at",
            "in_progress",
            "in_progress_since",
            "last_polled_at",
            "last_success_at",
            "failure_count",
            "status",
        ]


class FeedItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = FeedItem
        fields = "__all__"


class SitemapSubscriptionSerializer(TenantScopedSerializer):
    class Meta:
        model = SitemapSubscription
        fields = "__all__"
        read_only_fields = [
            "organization",
            "workspace",
            "next_poll_at",
            "in_progress",
            "in_progress_since",
            "last_polled_at",
            "last_success_at",
            "failure_count",
            "status",
        ]


class SitemapURLSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = SitemapURLSnapshot
        fields = "__all__"


class JobRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = JobRun
        fields = "__all__"


class AlertRuleSerializer(TenantScopedSerializer):
    class Meta:
        model = AlertRule
        fields = "__all__"
        read_only_fields = ["organization"]


class AlertDeliverySerializer(serializers.ModelSerializer):
    class Meta:
        model = AlertDelivery
        fields = "__all__"


class InvitationSerializer(serializers.ModelSerializer):
    """Token is returned only when ``include_raw_token`` is set on serializer context (create)."""

    token = serializers.SerializerMethodField()

    class Meta:
        from accounts.models import Invitation

        model = Invitation
        fields = ["id", "email", "role", "token", "accepted_at", "expires_at", "created_at"]
        read_only_fields = ["id", "token", "accepted_at", "expires_at", "created_at"]

    def get_token(self, obj) -> str | None:
        if not self.context.get("include_raw_token"):
            return None
        return getattr(obj, "raw_token", None)
