"""Django admin registrations for customdomains."""

from django.contrib import admin

from .models import CustomDomain

admin.site.register(CustomDomain)
