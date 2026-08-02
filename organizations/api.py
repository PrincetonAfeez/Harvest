"""REST API views for organizations."""

from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from api.permissions import OrganizationScopedPermission
from api.tenancy import request_organization

from . import services
from .models import Membership


class OrganizationViewSet(viewsets.ViewSet):
    """Tenant self-service: data export (access) and deletion (erasure)."""

    permission_classes = [OrganizationScopedPermission]

    def _require_owner(self, request, organization):
        # Destructive/export actions require a session Owner — API keys never qualify.
        if getattr(request, "organization", None) is not None and not (
            request.user and request.user.is_authenticated
        ):
            return False
        return Membership.objects.filter(
            user=request.user, organization=organization, role=Membership.Role.OWNER
        ).exists()

    def list(self, request):
        org = request_organization(request)
        return Response({"id": org.id, "name": org.name, "slug": org.slug,
                         "data_residency": org.data_residency, "is_suspended": org.is_suspended})

    @action(detail=False, methods=["get"])
    def export(self, request):
        org = request_organization(request)
        if not self._require_owner(request, org):
            return Response({"error": {"code": "forbidden", "message": "Only owners can export organization data."}},
                            status=status.HTTP_403_FORBIDDEN)
        return Response(services.export_organization(org))

    @action(detail=False, methods=["post"])
    def delete_organization(self, request):
        org = request_organization(request)
        if not self._require_owner(request, org):
            return Response({"error": {"code": "forbidden", "message": "Only owners can delete an organization."}},
                            status=status.HTTP_403_FORBIDDEN)
        if request.data.get("confirm") != org.slug:
            return Response(
                {"error": {"code": "confirmation_required",
                           "message": f"Send {{\"confirm\": \"{org.slug}\"}} to confirm irreversible deletion."}},
                status=status.HTTP_400_BAD_REQUEST,
            )
        result = services.delete_organization(
            org,
            requested_by=getattr(request.user, "username", "") or "api-key",
            reason=request.data.get("reason", ""),
        )
        return Response({"deleted": True, "record_id": result["record_id"]}, status=status.HTTP_200_OK)
