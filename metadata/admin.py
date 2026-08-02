"""Django admin registrations for metadata."""

from django.contrib import admin

from .models import ContentSnapshot, MetadataSnapshot

admin.site.register(MetadataSnapshot)
admin.site.register(ContentSnapshot)
