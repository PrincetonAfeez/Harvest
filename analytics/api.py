"""REST API views for analytics."""

from rest_framework import response, serializers, viewsets

from api.permissions import OrganizationScopedPermission
from api.tenancy import request_organization
from api.views import OrganizationScopedViewSet

from .models import ClickRollup
from .services import top_stats


class ClickRollupSerializer(serializers.ModelSerializer):
    class Meta:
        model = ClickRollup
        fields = "__all__"
        read_only_fields = [f.name for f in ClickRollup._meta.fields]


class AnalyticsViewSet(viewsets.ViewSet):
    """GET-only summary endpoint returning aggregated click stats for the org.

    Optionally filter to one short link via ``?short_link=<id>``.
    """

    permission_classes = [OrganizationScopedPermission]

    def list(self, request):
        return response.Response(
            top_stats(
                request_organization(request),
                short_link=request.query_params.get("short_link"),
            )
        )


class ClickRollupViewSet(OrganizationScopedViewSet):
    """Read-only listing of raw daily rollup rows, scoped to the caller's org."""

    queryset = ClickRollup.objects.all()
    serializer_class = ClickRollupSerializer
    http_method_names = ["get"]
