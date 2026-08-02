"""DRF serializers and viewsets for managing status pages within an organization."""
from rest_framework import serializers
from rest_framework.exceptions import ValidationError as DRFValidationError

from api.tenancy import request_organization
from api.views import OrganizationScopedViewSet
from monitoring.models import HealthMonitor

from .models import StatusPage, StatusPageComponent


class StatusPageSerializer(serializers.ModelSerializer):
    class Meta:
        model = StatusPage
        fields = [
            "id",
            "organization",
            "name",
            "slug",
            "description",
            "is_public",
            "show_uptime",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["organization"]


class StatusPageComponentSerializer(serializers.ModelSerializer):
    class Meta:
        model = StatusPageComponent
        fields = [
            "id",
            "status_page",
            "name",
            "monitor",
            "display_order",
            "created_at",
            "updated_at",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None:
            try:
                org = request_organization(request)
            except Exception:  # noqa: BLE001
                org = None
            if org is not None:
                self.fields["status_page"].queryset = StatusPage.objects.filter(organization=org)
                self.fields["monitor"].queryset = HealthMonitor.objects.filter(organization=org)

    def validate(self, attrs):
        status_page = attrs.get("status_page") or getattr(self.instance, "status_page", None)
        monitor = attrs.get("monitor") if "monitor" in attrs else getattr(self.instance, "monitor", None)
        if status_page is not None and monitor is not None:
            if monitor.organization_id != status_page.organization_id:
                raise DRFValidationError({"monitor": "Monitor must belong to the same organization as the status page."})
        return attrs


class StatusPageViewSet(OrganizationScopedViewSet):
    queryset = StatusPage.objects.all()
    serializer_class = StatusPageSerializer


class StatusPageComponentViewSet(OrganizationScopedViewSet):
    queryset = StatusPageComponent.objects.all()
    serializer_class = StatusPageComponentSerializer

    def get_queryset(self):
        # Components carry no direct organization FK; scope through the parent page.
        organization = request_organization(self.request)
        return (
            StatusPageComponent.objects.filter(status_page__organization=organization)
            .order_by("-created_at")
        )

    def perform_create(self, serializer):
        organization = request_organization(self.request)
        status_page = serializer.validated_data.get("status_page")
        if status_page is None or status_page.organization_id != organization.id:
            raise DRFValidationError({"status_page": "Unknown status page."})
        monitor = serializer.validated_data.get("monitor")
        if monitor is not None and monitor.organization_id != organization.id:
            raise DRFValidationError({"monitor": "Unknown monitor."})
        serializer.save()

    def perform_update(self, serializer):
        organization = request_organization(self.request)
        status_page = serializer.validated_data.get("status_page", serializer.instance.status_page)
        if status_page.organization_id != organization.id:
            raise DRFValidationError({"status_page": "Unknown status page."})
        monitor = serializer.validated_data.get("monitor", serializer.instance.monitor)
        if monitor is not None and monitor.organization_id != organization.id:
            raise DRFValidationError({"monitor": "Unknown monitor."})
        serializer.save()
