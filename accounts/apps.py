"""Django AppConfig for user accounts, auth, SSO, and SCIM."""

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"
