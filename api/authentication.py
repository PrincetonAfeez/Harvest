"""DRF authentication backends."""

from django.contrib.auth.models import AnonymousUser
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework import authentication, exceptions

from organizations.models import OrganizationAPIKey


class OrganizationAPIKeyAuthentication(authentication.BaseAuthentication):
    keyword = "Bearer"

    def authenticate_header(self, request):
        # Ensures failed credentials yield 401 (not 403) with a WWW-Authenticate header.
        return self.keyword

    def authenticate(self, request):
        header = authentication.get_authorization_header(request).decode("utf-8")
        if not header:
            return None
        try:
            keyword, raw_key = header.split(" ", 1)
        except ValueError:
            return None
        if keyword != self.keyword or not raw_key.startswith("hvst_"):
            return None
        key = OrganizationAPIKey.objects.select_related("organization").filter(
            key_hash=OrganizationAPIKey.hash_key(raw_key),
            is_active=True,
            organization__is_suspended=False,
        ).first()
        if not key:
            raise exceptions.AuthenticationFailed("Invalid API key.")
        if key.is_expired:
            raise exceptions.AuthenticationFailed("API key has expired.")
        if not _ip_allowed(key.organization, request):
            raise exceptions.AuthenticationFailed("Request IP is not in this organization's API allowlist.")
        key.mark_used()
        request.organization = key.organization
        return (AnonymousUser(), key)


def _ip_allowed(organization, request) -> bool:
    cidrs = organization.api_allowed_cidrs or []
    if not cidrs:
        return True
    import ipaddress

    from harvest.netutils import client_ip

    remote = client_ip(request)
    try:
        ip = ipaddress.ip_address(remote)
    except ValueError:
        return False
    for cidr in cidrs:
        try:
            if ip in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            continue
    return False


class OrganizationAPIKeyScheme(OpenApiAuthenticationExtension):
    """Documents the Bearer API-key scheme in the generated OpenAPI schema."""

    target_class = "api.authentication.OrganizationAPIKeyAuthentication"
    name = "OrganizationAPIKey"

    def get_security_definition(self, auto_schema):
        return {
            "type": "http",
            "scheme": "bearer",
            "description": "Organization-scoped API key, sent as `Authorization: Bearer hvst_...`.",
        }
