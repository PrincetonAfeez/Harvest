"""Django admin registrations for urls."""

from django.contrib import admin

from .models import URLAsset


@admin.register(URLAsset)
class URLAssetAdmin(admin.ModelAdmin):
    list_display = ("normalized_url", "organization", "workspace", "status", "created_at")
    list_filter = ("status", "scheme")
    search_fields = ("normalized_url", "hostname", "public_id")
