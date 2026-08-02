"""Django admin registrations for redirects."""

from django.contrib import admin

from .models import RedirectHop, RedirectTrace

admin.site.register(RedirectTrace)
admin.site.register(RedirectHop)
