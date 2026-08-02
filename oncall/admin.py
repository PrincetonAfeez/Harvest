"""Django admin registrations for oncall."""

from django.contrib import admin

from .models import (
    EscalationPolicy,
    EscalationStep,
    MaintenanceWindow,
    OnCallMember,
    OnCallSchedule,
)

admin.site.register(MaintenanceWindow)
admin.site.register(OnCallSchedule)
admin.site.register(OnCallMember)
admin.site.register(EscalationPolicy)
admin.site.register(EscalationStep)
