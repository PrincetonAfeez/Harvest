"""Django AppConfig for audit trail, domain events, and SIEM streaming."""

from django.apps import AppConfig


class AuditConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "audit"
