"""REST API views for accounts."""

from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from api.permissions import OrganizationScopedPermission
from api.tenancy import request_organization
from api.throttling import AuthAnonRateThrottle

from . import services
from .models import ScimToken


def _err(code, message, http):
    return Response({"error": {"code": code, "message": message}}, status=http)


class SignupView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [AuthAnonRateThrottle]

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        password = request.data.get("password") or ""
        org_name = request.data.get("organization") or ""
        if not email or "@" not in email:
            return _err("invalid_email", "A valid email is required.", status.HTTP_400_BAD_REQUEST)
        try:
            validate_password(password)
        except DjangoValidationError as exc:
            return _err("weak_password", " ".join(exc.messages), status.HTTP_400_BAD_REQUEST)
        # Explicit agreement is recorded at account creation (see LAUNCH terms/privacy).
        if not request.data.get("accept_terms"):
            return _err(
                "terms_not_accepted",
                f"You must accept the Terms of Service ({settings.HARVEST_TERMS_URL}) and "
                f"Privacy Policy ({settings.HARVEST_PRIVACY_URL}) to create an account.",
                status.HTTP_400_BAD_REQUEST,
            )
        try:
            user, org, ws, verification = services.register_organization(
                email, password, org_name, full_name=request.data.get("name", "")
            )
        except ValueError as exc:
            return _err("signup_failed", str(exc), status.HTTP_409_CONFLICT)
        return Response(
            {"organization": {"id": org.id, "slug": org.slug}, "workspace": ws.id,
             "email_verification_sent": True,
             "accepted": {"terms": settings.HARVEST_TERMS_URL, "privacy": settings.HARVEST_PRIVACY_URL}},
            status=status.HTTP_201_CREATED,
        )


class VerifyEmailView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [AuthAnonRateThrottle]

    def post(self, request):
        ok = services.verify_email(request.data.get("token", ""))
        if not ok:
            return _err("invalid_token", "Invalid or expired verification token.", status.HTTP_400_BAD_REQUEST)
        return Response({"verified": True})


class ResendVerificationView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [AuthAnonRateThrottle]

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        services.resend_verification(email)
        # Always 202 — never reveal whether the address exists or is verified.
        return Response({"sent": True}, status=status.HTTP_202_ACCEPTED)


class OnboardingView(APIView):
    permission_classes = [OrganizationScopedPermission]

    def get(self, request):
        return Response(services.onboarding_status(request_organization(request)))


class SSOLoginView(APIView):
    """SSO assertion consumer (JIT provisioning + first-party session).

    Requires an assertion signed with the SSOConnection's signing_secret. An
    email alone never mints a session.
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [AuthAnonRateThrottle]

    def post(self, request):
        from harvest.flags import flag_enabled

        if not flag_enabled("sso"):
            return _err("feature_disabled", "SSO is temporarily disabled.", status.HTTP_503_SERVICE_UNAVAILABLE)
        email = (request.data.get("email") or "").strip().lower()
        if not email:
            return _err("invalid_email", "Email is required.", status.HTTP_400_BAD_REQUEST)
        # Unsigned logins are a dev-only affordance and are hard-disabled in production.
        allow_unsigned = bool(getattr(settings, "HARVEST_SSO_ALLOW_UNSIGNED", False)) and not getattr(
            settings, "IS_PRODUCTION", False
        )
        try:
            user, org, membership = services.sso_login(
                email,
                assertion=request.data.get("assertion", ""),
                external_id=request.data.get("external_id", ""),
                allow_unsigned=allow_unsigned,
            )
        except PermissionDenied as exc:
            return _err("invalid_assertion", str(exc), status.HTTP_401_UNAUTHORIZED)
        except ValueError as exc:
            return _err("sso_unavailable", str(exc), status.HTTP_400_BAD_REQUEST)
        login(request, user)
        # Bind HTMX session org so multi-org users don't land on the wrong tenant.
        from web.org import set_web_organization

        set_web_organization(request, org.id)
        return Response({"organization": org.id, "role": membership.role})


class ScimUsersView(APIView):
    """Minimal SCIM-style provisioning. Auth via `Authorization: Bearer scim_...`."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def _org(self, request):
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer scim_"):
            return None
        raw = header.split(" ", 1)[1]
        token = ScimToken.objects.filter(token_hash=ScimToken.hash_token(raw), is_active=True).select_related(
            "organization"
        ).first()
        if token is None:
            return None
        if token.organization.is_suspended:
            return None
        return token.organization

    def post(self, request):
        org = self._org(request)
        if org is None:
            return _err("unauthorized", "Invalid SCIM token.", status.HTTP_401_UNAUTHORIZED)
        email = (request.data.get("userName") or request.data.get("email") or "").strip().lower()
        if not email:
            return _err("invalid", "userName (email) is required.", status.HTTP_400_BAD_REQUEST)
        active = request.data.get("active", True)
        role = request.data.get("role", "viewer")
        try:
            membership = services.scim_provision_user(org, email, active=active, role=role)
        except ValueError as exc:
            return _err("invalid_role", str(exc), status.HTTP_400_BAD_REQUEST)
        return Response(
            {"userName": email, "active": bool(membership)},
            status=status.HTTP_201_CREATED if membership else status.HTTP_200_OK,
        )
