"""Tenant/organization request context helpers."""

from organizations.services import organization_for_user


def request_organization(request):
    """Resolve the acting organization from an API key or the session user.

    Session users may target a specific org via the X-Organization-Id header
    (membership is still verified by organization_for_user).
    """
    organization = getattr(request, "organization", None)
    if organization is not None:
        return organization
    org_id = request.headers.get("X-Organization-Id") if hasattr(request, "headers") else None
    return organization_for_user(request.user, int(org_id) if org_id and org_id.isdigit() else None)
