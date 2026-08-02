"""Django admin registrations for shortlinks."""

from django.contrib import admin

from .models import AbuseReport, ClickEvent, ShortLink

admin.site.register(ShortLink)
admin.site.register(ClickEvent)
admin.site.register(AbuseReport)
