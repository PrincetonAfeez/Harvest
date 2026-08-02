"""REST API views for alerts."""

from rest_framework import serializers

from api.views import OrganizationScopedViewSet

from .models import NotificationChannel


class NotificationChannelSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationChannel
        fields = "__all__"
        read_only_fields = ["organization"]


class NotificationChannelViewSet(OrganizationScopedViewSet):
    queryset = NotificationChannel.objects.all()
    serializer_class = NotificationChannelSerializer
