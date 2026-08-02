"""Django AppConfig for heartbeat monitors and ping ingest."""

from django.apps import AppConfig


class HeartbeatsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "heartbeats"
