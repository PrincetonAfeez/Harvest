"""DRF permission classes."""

from rest_framework.permissions import SAFE_METHODS, BasePermission

from organizations.models import Membership

_MUTATION_ROLES = {Membership.Role.OWNER, Membership.Role.ADMIN, Membership.Role.ANALYST}


class OrganizationScopedPermission(BasePermission):
    def has_permission(self, request, view) -> bool:
        # API-key requests are organization-scoped and may mutate within that org.
        if getattr(request, "organization", None) is not None:
            return True
        if not (request.user and request.user.is_authenticated):
            return False
        if request.method in SAFE_METHODS:
            return True
        # Unsafe methods require a mutation-capable membership on the *target* org.
        from api.tenancy import request_organization

        try:
            organization = request_organization(request)
        except Exception:  # noqa: BLE001 - PermissionDenied / no org
            return False
        return Membership.objects.filter(
            user=request.user,
            organization=organization,
            organization__is_suspended=False,
            role__in=_MUTATION_ROLES,
        ).exists()

    def has_object_permission(self, request, view, obj) -> bool:
        organization = getattr(obj, "organization", None)
        if organization is None and hasattr(obj, "status_page"):
            organization = getattr(obj.status_page, "organization", None)
        if organization is None and hasattr(obj, "short_link"):
            organization = getattr(obj.short_link, "organization", None)
        if organization is None and hasattr(obj, "report"):
            organization = getattr(obj.report, "organization", None)
        if organization is None and hasattr(obj, "schedule"):
            organization = getattr(obj.schedule, "organization", None)
        if organization is None and hasattr(obj, "policy"):
            organization = getattr(obj.policy, "organization", None)
        if getattr(request, "organization", None) is not None:
            return organization == request.organization
        membership = Membership.objects.filter(user=request.user, organization=organization).first()
        if membership is None:
            return False
        if request.method in SAFE_METHODS:
            return True
        return membership.role in _MUTATION_ROLES
