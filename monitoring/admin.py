"""Django admin registrations for monitoring."""

from django.contrib import admin

from .models import HealthMonitor, Incident, MonitorCheck

admin.site.register(HealthMonitor)
admin.site.register(MonitorCheck)
admin.site.register(Incident)
