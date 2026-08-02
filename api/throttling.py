"""Request rate-limiting helpers."""

from rest_framework.throttling import SimpleRateThrottle


class _OrgScopedThrottle(SimpleRateThrottle):
    scope = "organization"

    def get_cache_key(self, request, view):
        organization = getattr(request, "organization", None)
        if organization is not None:
            ident = f"org:{organization.id}"
        elif request.user and request.user.is_authenticated:
            ident = f"user:{request.user.pk}"
        else:
            return None  # anonymous requests fall through to AnonRateThrottle
        return self.cache_format % {"scope": self.scope, "ident": ident}


class OrganizationRateThrottle(_OrgScopedThrottle):
    scope = "organization"


class URLSubmissionThrottle(_OrgScopedThrottle):
    scope = "url_submission"


class ShortLinkCreationThrottle(_OrgScopedThrottle):
    scope = "shortlink_creation"


class AuthAnonRateThrottle(SimpleRateThrottle):
    """Tighter IP throttle for unauthenticated auth endpoints (signup/SSO/verify)."""

    scope = "auth_anon"

    def get_cache_key(self, request, view):
        if request.user and request.user.is_authenticated:
            return None
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}
