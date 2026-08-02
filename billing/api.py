"""REST API views for billing."""

from rest_framework import decorators, response, serializers, status, viewsets
from rest_framework.permissions import AllowAny

from api.permissions import OrganizationScopedPermission
from api.tenancy import request_organization
from organizations.models import Membership

from . import services
from .models import Invoice, Plan, Subscription


class PlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = Plan
        fields = ["id", "code", "name", "price_cents", "currency", "interval", "trial_days", "limits", "features"]


class SubscriptionSerializer(serializers.ModelSerializer):
    plan = PlanSerializer(read_only=True)

    class Meta:
        model = Subscription
        fields = ["id", "plan", "status", "seats", "current_period_start", "current_period_end",
                  "trial_end", "cancel_at_period_end"]


class InvoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Invoice
        fields = "__all__"


def _require_owner(request, organization) -> bool:
    """Billing mutations require a session Owner — API keys never qualify."""
    if getattr(request, "organization", None) is not None and not (
        request.user and request.user.is_authenticated
    ):
        return False
    return Membership.objects.filter(
        user=request.user, organization=organization, role=Membership.Role.OWNER
    ).exists()


class PlanViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Plan.objects.filter(is_public=True).order_by("price_cents")
    serializer_class = PlanSerializer
    permission_classes = [AllowAny]  # public pricing catalogue
    authentication_classes = []


class SubscriptionViewSet(viewsets.ViewSet):
    permission_classes = [OrganizationScopedPermission]

    def list(self, request):
        org = request_organization(request)
        sub = services.ensure_free_subscription(org)
        return response.Response(SubscriptionSerializer(sub).data)

    @decorators.action(detail=False, methods=["post"])
    def change_plan(self, request):
        org = request_organization(request)
        if not _require_owner(request, org):
            return response.Response(
                {"error": {"code": "forbidden", "message": "Only owners can change the billing plan."}},
                status=status.HTTP_403_FORBIDDEN,
            )
        from harvest.flags import flag_enabled

        if not flag_enabled("billing"):
            return response.Response(
                {"error": {"code": "feature_disabled", "message": "Billing is temporarily disabled."}},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        code = request.data.get("plan")
        plan = Plan.objects.filter(code=code, is_public=True).first()
        if plan is None:
            return response.Response(
                {"error": {"code": "invalid_plan", "message": "Unknown plan."}},
                status=status.HTTP_400_BAD_REQUEST,
            )
        sub = services.change_plan(org, plan)
        return response.Response(SubscriptionSerializer(sub).data)

    @decorators.action(detail=False, methods=["post"])
    def cancel(self, request):
        org = request_organization(request)
        if not _require_owner(request, org):
            return response.Response(
                {"error": {"code": "forbidden", "message": "Only owners can cancel the subscription."}},
                status=status.HTTP_403_FORBIDDEN,
            )
        from harvest.flags import flag_enabled

        if not flag_enabled("billing"):
            return response.Response(
                {"error": {"code": "feature_disabled", "message": "Billing is temporarily disabled."}},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        sub = services.cancel(org, at_period_end=request.data.get("at_period_end", True))
        return response.Response(SubscriptionSerializer(sub).data)

    @decorators.action(detail=False, methods=["post"])
    def payment_method(self, request):
        org = request_organization(request)
        if not _require_owner(request, org):
            return response.Response(
                {"error": {"code": "forbidden", "message": "Only owners can update payment methods."}},
                status=status.HTTP_403_FORBIDDEN,
            )
        from harvest.flags import flag_enabled

        if not flag_enabled("billing"):
            return response.Response(
                {"error": {"code": "feature_disabled", "message": "Billing is temporarily disabled."}},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        pm = services.attach_payment_method(
            org,
            brand=request.data.get("brand", "visa"),
            last4=str(request.data.get("last4", "4242"))[:4],
            token=request.data.get("token"),
        )
        return response.Response({"brand": pm.brand, "last4": pm.last4, "is_default": pm.is_default},
                                 status=status.HTTP_201_CREATED)


class InvoiceViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = InvoiceSerializer
    permission_classes = [OrganizationScopedPermission]

    def get_queryset(self):
        return Invoice.objects.filter(organization=request_organization(self.request)).order_by("-created_at")
