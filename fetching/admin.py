"""Django admin registrations for fetching."""

from django.contrib import admin

from .models import FetchSnapshot


@admin.register(FetchSnapshot)
class FetchSnapshotAdmin(admin.ModelAdmin):
    list_display = ("requested_url", "status_code", "failure_category", "created_at")
    search_fields = ("requested_url", "final_url")
