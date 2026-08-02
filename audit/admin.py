"""Django admin registrations for audit."""

from django.contrib import admin

from .models import AuditEvent, DomainEvent, OutboxEvent

admin.site.register(AuditEvent)
admin.site.register(DomainEvent)
admin.site.register(OutboxEvent)
