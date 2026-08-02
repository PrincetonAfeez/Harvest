"""Django admin registrations for analytics."""

from django.contrib import admin

from .models import ClickRollup

admin.site.register(ClickRollup)
