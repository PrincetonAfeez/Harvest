"""REST API views for reports."""

from django.utils import timezone
from rest_framework import decorators, response
from rest_framework import serializers as drf_serializers

from api.tenancy import request_organization
from api.views import OrganizationScopedViewSet

from .models import ReportRun, ScheduledReport
from .services import run_report


class ScheduledReportSerializer(drf_serializers.ModelSerializer):
    class Meta:
        model = ScheduledReport
        fields = "__all__"
        read_only_fields = ["organization", "last_sent_at", "next_run_at"]
        # next_run_at is assigned server-side on create / advanced by the scheduler.
        extra_kwargs = {"next_run_at": {"required": False}}


class ReportRunSerializer(drf_serializers.ModelSerializer):
    class Meta:
        model = ReportRun
        fields = "__all__"


class ScheduledReportViewSet(OrganizationScopedViewSet):
    queryset = ScheduledReport.objects.all()
    serializer_class = ScheduledReportSerializer

    def perform_create(self, serializer):
        serializer.save(
            organization=request_organization(self.request),
            next_run_at=timezone.now(),
        )

    @decorators.action(detail=True, methods=["post"])
    def run_now(self, request, pk=None):
        report = self.get_object()
        run = run_report(report)
        return response.Response(ReportRunSerializer(run).data)


class ReportRunViewSet(OrganizationScopedViewSet):
    queryset = ReportRun.objects.all()
    serializer_class = ReportRunSerializer
    http_method_names = ["get"]

    def get_queryset(self):
        return self.queryset.filter(
            report__organization=request_organization(self.request)
        ).order_by("-created_at")
