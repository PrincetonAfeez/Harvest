"""REST API views for shortlinks."""

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import ValidationError as DRFValidationError

from api.tenancy import request_organization
from api.views import OrganizationScopedViewSet
from urls.normalization import normalize_url

from .models import LinkVariant, ShortLink
from .services import screen_destination


class LinkVariantSerializer(serializers.ModelSerializer):
    class Meta:
        model = LinkVariant
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None and "short_link" in self.fields:
            try:
                org = request_organization(request)
                self.fields["short_link"].queryset = ShortLink.objects.filter(organization=org)
            except Exception:  # noqa: BLE001
                pass

    def validate_destination_url(self, value: str) -> str:
        try:
            normalized = normalize_url(value)
        except DjangoValidationError as exc:
            raise DRFValidationError(exc.messages) from exc
        request = self.context.get("request")
        org = None
        if request is not None:
            try:
                org = request_organization(request)
            except Exception:  # noqa: BLE001
                org = None
        if screen_destination(normalized.normalized_url, org) == "flagged":
            raise DRFValidationError("Destination URL failed abuse screening.")
        return normalized.normalized_url


class LinkVariantViewSet(OrganizationScopedViewSet):
    queryset = LinkVariant.objects.all()
    serializer_class = LinkVariantSerializer

    def get_queryset(self):
        return LinkVariant.objects.filter(
            short_link__organization=request_organization(self.request)
        ).order_by("-created_at")

    def perform_create(self, serializer):
        organization = request_organization(self.request)
        link = serializer.validated_data.get("short_link")
        if link is None or link.organization_id != organization.id:
            raise DRFValidationError({"short_link": "Unknown short link."})
        serializer.save()
        if not link.has_variants:
            ShortLink.objects.filter(id=link.id).update(has_variants=True)
            from .services import invalidate_cache
            invalidate_cache(link.short_code)  # .update() bypasses the post_save signal

    def perform_update(self, serializer):
        organization = request_organization(self.request)
        link = serializer.validated_data.get("short_link", serializer.instance.short_link)
        if link.organization_id != organization.id:
            raise DRFValidationError({"short_link": "Unknown short link."})
        serializer.save()
        from .services import invalidate_cache
        invalidate_cache(link.short_code)
