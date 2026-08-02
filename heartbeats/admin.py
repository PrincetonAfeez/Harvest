"""Django admin registrations for heartbeats."""

from django.contrib import admin

from .models import Heartbeat, HeartbeatEvent

admin.site.register(Heartbeat)
admin.site.register(HeartbeatEvent)
