"""Django AppConfig for custom domain verification and routing."""

from django.apps import AppConfig


class CustomdomainsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "customdomains"
