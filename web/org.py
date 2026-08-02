"""Session-scoped organization selection for the HTMX web UI."""

from django.core.exceptions import PermissionDenied

from organizations.models import Organization
from organizations.services import organization_for_user

SESSION_ORG_KEY = "harvest_organization_id"


def organizations_for_user(user):
    return list(
        Organization.objects.filter(memberships__user=user, is_suspended=False)
        .distinct()
        .order_by("name", "id")
    )


def resolve_web_organization(request):
    """Return the active org for a logged-in web session.

    Multi-org users select via session (set by ``switch_organization``). When
    unset, the first membership is chosen so the UI remains usable.
    """
    user = request.user
    org_id = request.session.get(SESSION_ORG_KEY)
    if org_id:
        try:
            return organization_for_user(user, organization_id=int(org_id))
        except (PermissionDenied, TypeError, ValueError):
            request.session.pop(SESSION_ORG_KEY, None)

    orgs = organizations_for_user(user)
    if not orgs:
        raise PermissionDenied("No organization access.")
    request.session[SESSION_ORG_KEY] = orgs[0].id
    return orgs[0]


def set_web_organization(request, organization_id: int) -> Organization:
    org = organization_for_user(request.user, organization_id=int(organization_id))
    request.session[SESSION_ORG_KEY] = org.id
    return org
