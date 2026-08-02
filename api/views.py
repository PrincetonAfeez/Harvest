"""HTTP views for api."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework import decorators, response, status, viewsets
from rest_framework.exceptions import ValidationError as DRFValidationError

from alerts.models import AlertDelivery, AlertRule
from feeds.models import FeedItem, FeedSubscription
from jobs.models import JobRun
from jobs.tasks import enrich_url_asset
from metadata.models import ContentSnapshot, MetadataSnapshot
from monitoring.models import HealthMonitor, Incident, MonitorCheck
from organizations.models import TenantContext
from organizations.services import (
    QuotaExceeded,
    ensure_can_create_monitor,
    ensure_can_create_short_link,
    ensure_can_create_url_asset,
    record_usage,
    workspace_for_user,
)
from redirects.models import RedirectTrace
from shortlinks.models import ShortLink
from shortlinks.services import create_short_link, invalidate_cache, screen_destination
from sitemaps.models import SitemapSubscription, SitemapURLSnapshot
from urls.models import URLAsset
from urls.services import get_or_create_url_asset

from . import idempotency
from .permissions import OrganizationScopedPermission
from .serializers import (
    AlertDeliverySerializer,
    AlertRuleSerializer,
    ContentSnapshotSerializer,
    FeedItemSerializer,
    FeedSubscriptionSerializer,
    HealthMonitorSerializer,
    IncidentSerializer,
    InvitationSerializer,
    JobRunSerializer,
    MetadataSnapshotSerializer,
    MonitorCheckSerializer,
    RedirectTraceSerializer,
    ShortLinkSerializer,
    SitemapSubscriptionSerializer,
    SitemapURLSnapshotSerializer,
    URLAssetSerializer,
)
from .tenancy import request_organization
from .throttling import ShortLinkCreationThrottle, URLSubmissionThrottle


def _quota_response(exc: QuotaExceeded):
    return response.Response(
        {"error": {"code": "quota_exceeded", "message": str(exc), "details": {"dimension": exc.dimension}}},
        status=status.HTTP_429_TOO_MANY_REQUESTS,
    )


def _require(data, field):
    value = data.get(field)
    if value in (None, ""):
        raise DRFValidationError({field: "This field is required."})
    return value


def _lookup_asset(data, field, organization) -> URLAsset:
    asset_id = _require(data, field)
    try:
        return URLAsset.objects.get(id=int(asset_id), organization=organization)
    except (TypeError, ValueError) as exc:
        raise DRFValidationError({field: "Must be a valid id."}) from exc
    except URLAsset.DoesNotExist as exc:
        raise DRFValidationError({field: "Unknown URL asset."}) from exc


def _can_clear_shortlink_caps(request, organization) -> bool:
    from organizations.models import Membership

    if getattr(request, "organization", None) is not None and not (
        request.user and request.user.is_authenticated
    ):
        return False  # API keys cannot clear caps
    return Membership.objects.filter(
        user=request.user,
        organization=organization,
        role__in={Membership.Role.OWNER, Membership.Role.ADMIN},
    ).exists()


class OrganizationScopedViewSet(viewsets.ModelViewSet):
    permission_classes = [OrganizationScopedPermission]

    def get_queryset(self):
        return self.queryset.filter(organization=request_organization(self.request)).order_by("-created_at")

    def perform_create(self, serializer):
        serializer.save(organization=request_organization(self.request))


class URLAssetViewSet(OrganizationScopedViewSet):
    queryset = URLAsset.objects.all()
    serializer_class = URLAssetSerializer
    throttle_classes = [URLSubmissionThrottle]

    def get_queryset(self):
        """Tombstoned assets are excluded from reads unless explicitly requested
        (?include_deleted=1). See docs/data-policy.md 'Deletion semantics'."""
        queryset = super().get_queryset()
        if self.request.query_params.get("include_deleted") != "1":
            queryset = queryset.exclude(status=URLAsset.Status.DELETED)
        tag = self.request.query_params.get("tag")
        if tag:
            queryset = queryset.filter(tags__name=tag)
        return queryset

    def destroy(self, request, *args, **kwargs):
        """DELETE soft-deletes: evidence (snapshots, audit) survives for retention;
        the asset stops appearing in reads and stops counting against quota."""
        from urls.services import soft_delete_url_asset
        asset = self.get_object()
        ctx = TenantContext(asset.organization, asset.workspace, request.user)
        soft_delete_url_asset(ctx, asset, actor=request.user)
        return response.Response(status=status.HTTP_204_NO_CONTENT)

    @decorators.action(detail=True, methods=["post"])
    def restore(self, request, pk=None):
        from urls.services import restore_url_asset
        # Must bypass the tombstone filter — the target is by definition deleted.
        organization = request_organization(request)
        asset = _lookup_asset({"url_asset": pk}, "url_asset", organization)
        self.check_object_permissions(request, asset)
        ctx = TenantContext(asset.organization, asset.workspace, request.user)
        try:
            restore_url_asset(ctx, asset, actor=request.user)
        except QuotaExceeded as exc:
            return _quota_response(exc)
        return response.Response(self.get_serializer(asset).data)

    def create(self, request, *args, **kwargs):
        organization = request_organization(request)
        key = idempotency.idempotency_key(request)
        lock_held = False
        if key:
            try:
                cached = idempotency.get_cached(organization.id, key, request)
            except idempotency.IdempotencyBodyMismatch as exc:
                return response.Response(
                    {"error": {"code": "idempotency_body_mismatch", "message": str(exc)}},
                    status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            if cached:
                return response.Response(cached["data"], status=cached["status"])
            if not idempotency.acquire_lock(organization.id, key, request):
                try:
                    cached = idempotency.get_cached(organization.id, key, request)
                except idempotency.IdempotencyBodyMismatch as exc:
                    return response.Response(
                        {"error": {"code": "idempotency_body_mismatch", "message": str(exc)}},
                        status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    )
                if cached:
                    return response.Response(cached["data"], status=cached["status"])
                return response.Response(
                    {"error": {"code": "idempotency_in_progress", "message": "Request with this key is in progress."}},
                    status=status.HTTP_409_CONFLICT,
                )
            lock_held = True
        try:
            workspace = (
                workspace_for_user(request.user, request.data.get("workspace"), organization=organization)
                if request.user and request.user.is_authenticated
                else None
            )
            if workspace is None:
                workspace = organization.workspaces.first()
            elif workspace.organization_id != organization.id:
                raise DRFValidationError({"workspace": "Workspace does not belong to this organization."})
            try:
                with transaction.atomic():
                    ensure_can_create_url_asset(organization)
                    ctx = TenantContext(organization, workspace, request.user)
                    try:
                        asset, created = get_or_create_url_asset(ctx, request.data.get("original_url", ""))
                    except ValidationError as exc:
                        raise DRFValidationError({"original_url": exc.messages}) from exc
                    if created:
                        record_usage(organization, "urls_submitted", 1, workspace)
                    job = JobRun.objects.create(
                        organization=asset.organization,
                        workspace=asset.workspace,
                        job_type="url_enrichment",
                        target_type="URLAsset",
                        target_id=str(asset.id),
                        idempotency_key=key or "",
                    )
            except QuotaExceeded as exc:
                return _quota_response(exc)
            transaction.on_commit(lambda: enrich_url_asset.delay(job.id, asset.id))
            serializer = self.get_serializer(asset)
            resp = response.Response(serializer.data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)
            if key:
                idempotency.store(organization.id, key, resp.status_code, serializer.data, request)
                lock_held = False
            return resp
        finally:
            if key and lock_held:
                idempotency.release_lock(organization.id, key, request)

    @decorators.action(detail=True, methods=["post"])
    def enrich(self, request, pk=None):
        asset = self.get_object()
        job = JobRun.objects.create(
            organization=asset.organization,
            workspace=asset.workspace,
            job_type="url_enrichment",
            target_type="URLAsset",
            target_id=str(asset.id),
        )
        transaction.on_commit(lambda: enrich_url_asset.delay(job.id, asset.id))
        return response.Response(JobRunSerializer(job).data, status=status.HTTP_202_ACCEPTED)


class MetadataSnapshotViewSet(OrganizationScopedViewSet):
    queryset = MetadataSnapshot.objects.all()
    serializer_class = MetadataSnapshotSerializer
    http_method_names = ["get"]


class ContentSnapshotViewSet(OrganizationScopedViewSet):
    queryset = ContentSnapshot.objects.all()
    serializer_class = ContentSnapshotSerializer
    http_method_names = ["get"]


class RedirectTraceViewSet(OrganizationScopedViewSet):
    queryset = RedirectTrace.objects.all()
    serializer_class = RedirectTraceSerializer
    http_method_names = ["get"]


class HealthMonitorViewSet(OrganizationScopedViewSet):
    queryset = HealthMonitor.objects.all()
    serializer_class = HealthMonitorSerializer

    def perform_create(self, serializer):
        organization = request_organization(self.request)
        asset = _lookup_asset(self.request.data, "url_asset", organization)
        try:
            with transaction.atomic():
                ensure_can_create_monitor(organization)
                serializer.save(
                    organization=asset.organization,
                    workspace=asset.workspace,
                    url_asset=asset,
                    next_check_at=timezone.now(),
                )
        except QuotaExceeded as exc:
            raise DRFValidationError({"quota": str(exc)}) from exc

    def perform_update(self, serializer):
        organization = request_organization(self.request)
        asset = serializer.validated_data.get("url_asset") or serializer.instance.url_asset
        if getattr(asset, "organization_id", None) != organization.id:
            asset = _lookup_asset({"url_asset": asset.pk}, "url_asset", organization)
        serializer.save(workspace=asset.workspace, url_asset=asset)


class MonitorCheckViewSet(OrganizationScopedViewSet):
    queryset = MonitorCheck.objects.all()
    serializer_class = MonitorCheckSerializer
    http_method_names = ["get"]


class IncidentViewSet(OrganizationScopedViewSet):
    queryset = Incident.objects.all()
    serializer_class = IncidentSerializer
    # Incidents are system-generated evidence; clients read and acknowledge only.
    http_method_names = ["get", "post"]  # POST is reserved for the acknowledge action below

    def create(self, request, *args, **kwargs):
        return response.Response(
            {"error": {"code": "method_not_allowed", "message": "Incidents cannot be created directly."}},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    @decorators.action(detail=True, methods=["post"])
    def acknowledge(self, request, pk=None):
        incident = self.get_object()
        incident.status = Incident.Status.ACKNOWLEDGED
        incident.acknowledged_at = timezone.now()
        incident.save(update_fields=["status", "acknowledged_at", "updated_at"])
        return response.Response(self.get_serializer(incident).data)


class ShortLinkViewSet(OrganizationScopedViewSet):
    queryset = ShortLink.objects.all()
    serializer_class = ShortLinkSerializer
    throttle_classes = [ShortLinkCreationThrottle]

    def create(self, request, *args, **kwargs):
        organization = request_organization(request)
        key = idempotency.idempotency_key(request)
        lock_held = False
        if key:
            try:
                cached = idempotency.get_cached(organization.id, key, request)
            except idempotency.IdempotencyBodyMismatch as exc:
                return response.Response(
                    {"error": {"code": "idempotency_body_mismatch", "message": str(exc)}},
                    status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            if cached:
                return response.Response(cached["data"], status=cached["status"])
            if not idempotency.acquire_lock(organization.id, key, request):
                try:
                    cached = idempotency.get_cached(organization.id, key, request)
                except idempotency.IdempotencyBodyMismatch as exc:
                    return response.Response(
                        {"error": {"code": "idempotency_body_mismatch", "message": str(exc)}},
                        status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    )
                if cached:
                    return response.Response(cached["data"], status=cached["status"])
                return response.Response(
                    {"error": {"code": "idempotency_in_progress", "message": "Request with this key is in progress."}},
                    status=status.HTTP_409_CONFLICT,
                )
            lock_held = True
        try:
            asset = _lookup_asset(request.data, "url_asset", organization)
            try:
                redirect_status = int(request.data.get("redirect_status", 302))
            except (TypeError, ValueError) as exc:
                raise DRFValidationError({"redirect_status": "Must be an integer."}) from exc
            try:
                with transaction.atomic():
                    ensure_can_create_short_link(organization)
                    ctx = TenantContext(organization, asset.workspace, request.user)
                    try:
                        link = create_short_link(
                            ctx,
                            asset,
                            custom_alias=request.data.get("custom_alias", ""),
                            redirect_status=redirect_status,
                        )
                    except ValidationError as exc:
                        raise DRFValidationError({"detail": exc.messages}) from exc
                    record_usage(organization, "short_links", 1, asset.workspace)
            except QuotaExceeded as exc:
                return _quota_response(exc)
            data = self.get_serializer(link).data
            if key:
                idempotency.store(organization.id, key, status.HTTP_201_CREATED, data, request)
                lock_held = False
            return response.Response(data, status=status.HTTP_201_CREATED)
        finally:
            if key and lock_held:
                idempotency.release_lock(organization.id, key, request)

    def perform_update(self, serializer):
        from django.core.exceptions import ValidationError as DjangoValidationError
        from urls.normalization import normalize_url

        organization = request_organization(self.request)
        destination_url = serializer.validated_data.pop("destination_url", None)
        # Only Owner/Admin may clear click/expiry caps.
        if "max_clicks" in serializer.validated_data and serializer.validated_data["max_clicks"] is None:
            if not _can_clear_shortlink_caps(self.request, organization):
                raise DRFValidationError({"max_clicks": "Only owners and admins can remove the click cap."})
        if "expires_at" in serializer.validated_data and serializer.validated_data["expires_at"] is None:
            if not _can_clear_shortlink_caps(self.request, organization):
                raise DRFValidationError({"expires_at": "Only owners and admins can remove expiry."})
        link = serializer.save()
        if destination_url is not None:
            try:
                normalized = normalize_url(destination_url).normalized_url
            except DjangoValidationError as exc:
                raise DRFValidationError({"destination_url": exc.messages}) from exc
            screening = screen_destination(normalized, organization)
            link.destination_url_snapshot = normalized
            link.screening_status = screening
            link.require_interstitial = screening == "flagged"
            link.save(
                update_fields=[
                    "destination_url_snapshot",
                    "screening_status",
                    "require_interstitial",
                    "updated_at",
                ]
            )
            invalidate_cache(link.short_code)

    def _public_url(self, link):
        from django.conf import settings
        return f"{settings.HARVEST_PUBLIC_BASE_URL.rstrip('/')}/r/{link.short_code}/"

    @decorators.action(detail=True, methods=["get"])
    def qr(self, request, pk=None):
        from django.http import HttpResponse

        from shortlinks.services import qr_svg
        link = self.get_object()
        svg = qr_svg(self._public_url(link))
        if svg is None:
            return response.Response(
                {"error": {"code": "qr_unavailable", "message": "QR generation library not installed."}},
                status=status.HTTP_501_NOT_IMPLEMENTED,
            )
        return HttpResponse(svg, content_type="image/svg+xml")

    @decorators.action(detail=True, methods=["post"])
    def utm(self, request, pk=None):
        from shortlinks.services import build_utm
        link = self.get_object()
        url = build_utm(
            link.destination_url_snapshot,
            source=request.data.get("source", ""), medium=request.data.get("medium", ""),
            campaign=request.data.get("campaign", ""), term=request.data.get("term", ""),
            content=request.data.get("content", ""),
        )
        return response.Response({"url": url})


class FeedSubscriptionViewSet(OrganizationScopedViewSet):
    queryset = FeedSubscription.objects.all()
    serializer_class = FeedSubscriptionSerializer

    def perform_create(self, serializer):
        organization = request_organization(self.request)
        asset = _lookup_asset(self.request.data, "url_asset", organization)
        serializer.save(
            organization=organization,
            workspace=asset.workspace,
            url_asset=asset,
            next_poll_at=timezone.now(),
        )

    def perform_update(self, serializer):
        organization = request_organization(self.request)
        asset = serializer.validated_data.get("url_asset") or serializer.instance.url_asset
        if getattr(asset, "organization_id", None) != organization.id:
            asset = _lookup_asset({"url_asset": asset.pk}, "url_asset", organization)
        serializer.save(workspace=asset.workspace, url_asset=asset)


class FeedItemViewSet(OrganizationScopedViewSet):
    queryset = FeedItem.objects.all()
    serializer_class = FeedItemSerializer
    http_method_names = ["get"]


class SitemapSubscriptionViewSet(OrganizationScopedViewSet):
    queryset = SitemapSubscription.objects.all()
    serializer_class = SitemapSubscriptionSerializer

    def perform_create(self, serializer):
        organization = request_organization(self.request)
        asset = _lookup_asset(self.request.data, "url_asset", organization)
        serializer.save(
            organization=organization,
            workspace=asset.workspace,
            url_asset=asset,
            next_poll_at=timezone.now(),
        )

    def perform_update(self, serializer):
        organization = request_organization(self.request)
        asset = serializer.validated_data.get("url_asset") or serializer.instance.url_asset
        if getattr(asset, "organization_id", None) != organization.id:
            asset = _lookup_asset({"url_asset": asset.pk}, "url_asset", organization)
        serializer.save(workspace=asset.workspace, url_asset=asset)


class SitemapURLSnapshotViewSet(OrganizationScopedViewSet):
    queryset = SitemapURLSnapshot.objects.all()
    serializer_class = SitemapURLSnapshotSerializer
    http_method_names = ["get"]


class JobRunViewSet(OrganizationScopedViewSet):
    queryset = JobRun.objects.all()
    serializer_class = JobRunSerializer
    http_method_names = ["get"]


class AlertRuleViewSet(OrganizationScopedViewSet):
    queryset = AlertRule.objects.all()
    serializer_class = AlertRuleSerializer


class AlertDeliveryViewSet(OrganizationScopedViewSet):
    queryset = AlertDelivery.objects.all()
    serializer_class = AlertDeliverySerializer
    http_method_names = ["get"]


class InvitationViewSet(OrganizationScopedViewSet):
    from accounts.models import Invitation as _Invitation

    serializer_class = InvitationSerializer
    queryset = _Invitation.objects.all()
    http_method_names = ["get", "post", "delete"]

    def get_queryset(self):
        from accounts.models import Invitation

        return Invitation.objects.filter(organization=request_organization(self.request)).order_by("-created_at")

    def create(self, request, *args, **kwargs):
        from accounts.models import Invitation
        from organizations.models import Membership

        organization = request_organization(request)
        # Inviting members is Owner/Admin only (session and API key).
        if getattr(request, "organization", None) is not None and not (
            request.user and request.user.is_authenticated
        ):
            return response.Response(
                {"error": {"code": "forbidden", "message": "API keys cannot create invitations."}},
                status=status.HTTP_403_FORBIDDEN,
            )
        membership = Membership.objects.filter(user=request.user, organization=organization).first()
        if membership is None or membership.role not in {Membership.Role.OWNER, Membership.Role.ADMIN}:
            return response.Response(
                {"error": {"code": "forbidden", "message": "Only owners and admins can invite members."}},
                status=status.HTTP_403_FORBIDDEN,
            )
        email = _require(request.data, "email")
        role = request.data.get("role", Membership.Role.VIEWER)
        if role not in Membership.Role.values:
            raise DRFValidationError({"role": "Invalid role."})
        if role == Membership.Role.OWNER:
            raise DRFValidationError({"role": "Cannot invite as owner; use ownership transfer."})
        try:
            invitation = Invitation.issue(organization, email, role=role, invited_by=request.user)
        except ValueError as exc:
            raise DRFValidationError({"email": str(exc)}) from exc
        serializer = self.get_serializer(invitation, context={**self.get_serializer_context(), "include_raw_token": True})
        return response.Response(serializer.data, status=status.HTTP_201_CREATED)

    @decorators.action(detail=False, methods=["post"], permission_classes=[])
    def accept(self, request):
        from accounts.services import accept_invitation

        if not (request.user and request.user.is_authenticated):
            return response.Response(
                {"error": {"code": "unauthorized", "message": "Sign in to accept an invitation."}},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        token = _require(request.data, "token")
        try:
            membership = accept_invitation(token, request.user)
        except ValueError as exc:
            raise DRFValidationError({"token": str(exc)}) from exc
        return response.Response(
            {"organization": membership.organization_id, "role": membership.role},
            status=status.HTTP_200_OK,
        )
