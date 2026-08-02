"""REST API views for urls."""

from rest_framework import serializers
from rest_framework.exceptions import ValidationError as DRFValidationError

from api.tenancy import request_organization
from api.views import OrganizationScopedViewSet

from .models import Collection, Tag, URLAsset


class TagSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tag
        fields = "__all__"
        read_only_fields = ["organization"]


class CollectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Collection
        fields = "__all__"
        read_only_fields = ["organization"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None and "assets" in self.fields:
            try:
                org = request_organization(request)
                self.fields["assets"].queryset = URLAsset.objects.filter(organization=org).exclude(
                    status=URLAsset.Status.DELETED
                )
            except Exception:  # noqa: BLE001
                pass

    def validate_assets(self, assets):
        request = self.context.get("request")
        if request is None:
            return assets
        org = request_organization(request)
        for asset in assets:
            if asset.organization_id != org.id:
                raise DRFValidationError("All assets must belong to this organization.")
        return assets


class TagViewSet(OrganizationScopedViewSet):
    queryset = Tag.objects.all()
    serializer_class = TagSerializer


class CollectionViewSet(OrganizationScopedViewSet):
    queryset = Collection.objects.all()
    serializer_class = CollectionSerializer

    def get_queryset(self):
        return Collection.objects.filter(organization=request_organization(self.request)).order_by("-created_at")
