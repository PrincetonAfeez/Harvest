"""Django admin registrations for statuspages."""

from django.contrib import admin

from .models import StatusPage, StatusPageComponent

admin.site.register(StatusPage)
admin.site.register(StatusPageComponent)
