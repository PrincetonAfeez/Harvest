"""Django AppConfig for outbound URL fetching and snapshots."""

from django.apps import AppConfig


class FetchingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "fetching"
