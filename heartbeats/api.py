"""REST API views for heartbeats."""

from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError as DRFValidationError

from api.tenancy import request_organization
from api.views import OrganizationScopedViewSet
from organizations.models import Workspace

from .models import Heartbeat


class HeartbeatSerializer(serializers.ModelSerializer):
    class Meta:
        model = Heartbeat
        fields = "__all__"
        read_only_fields = [
            "organization",
            "ping_token",
            "status",
            "last_ping_at",
            "expected_by",
            "consecutive_misses",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None and "workspace" in self.fields:
            try:
                org = request_organization(request)
                self.fields["workspace"].queryset = Workspace.objects.filter(organization=org, is_archived=False)
            except Exception:  # noqa: BLE001
                pass

    def validate_workspace(self, workspace):
        if workspace is None:
            return workspace
        request = self.context.get("request")
        if request is None:
            return workspace
        org = request_organization(request)
        if workspace.organization_id != org.id:
            raise DRFValidationError("Workspace must belong to this organization.")
        return workspace


class HeartbeatViewSet(OrganizationScopedViewSet):
    queryset = Heartbeat.objects.all()
    serializer_class = HeartbeatSerializer

    def perform_create(self, serializer):
        now = timezone.now()
        organization = request_organization(self.request)
        workspace = serializer.validated_data.get("workspace")
        if workspace is not None and workspace.organization_id != organization.id:
            raise DRFValidationError({"workspace": "Workspace must belong to this organization."})
        heartbeat = serializer.save(organization=organization)
        heartbeat.expected_by = now + timedelta(seconds=heartbeat.period_seconds + heartbeat.grace_seconds)
        heartbeat.save(update_fields=["expected_by", "updated_at"])

    def perform_update(self, serializer):
        organization = request_organization(self.request)
        workspace = serializer.validated_data.get("workspace", serializer.instance.workspace)
        if workspace is not None and workspace.organization_id != organization.id:
            raise DRFValidationError({"workspace": "Workspace must belong to this organization."})
        serializer.save()
