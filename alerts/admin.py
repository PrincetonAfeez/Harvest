"""Django admin registrations for alerts."""

from django.contrib import admin

from .models import AlertDelivery, AlertRule

admin.site.register(AlertRule)
admin.site.register(AlertDelivery)
