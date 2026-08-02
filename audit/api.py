"""REST API views for audit."""

from rest_framework import decorators, response, serializers

from api.tenancy import request_organization
from api.views import OrganizationScopedViewSet

from .models import AuditEvent, SiemStream


class AuditEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditEvent
        fields = ["id", "event_type", "reason", "target_type", "target_id", "payload", "created_at"]


class SiemStreamSerializer(serializers.ModelSerializer):
    class Meta:
        model = SiemStream
        fields = "__all__"
        read_only_fields = ["organization", "last_streamed_id"]


class AuditEventViewSet(OrganizationScopedViewSet):
    queryset = AuditEvent.objects.all()
    serializer_class = AuditEventSerializer
    http_method_names = ["get"]

    @decorators.action(detail=False, methods=["get"])
    def export(self, request):
        """Compliance export of the org's audit trail as a JSON bundle."""
        org = request_organization(request)
        events = AuditEvent.objects.filter(organization=org).order_by("created_at")[:10000]
        data = AuditEventSerializer(events, many=True).data
        return response.Response({"organization": org.id, "count": len(data), "events": data})


class SiemStreamViewSet(OrganizationScopedViewSet):
    queryset = SiemStream.objects.all()
    serializer_class = SiemStreamSerializer
