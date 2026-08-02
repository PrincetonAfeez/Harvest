"""Django admin registrations for sitemaps."""

from django.contrib import admin

from .models import SitemapSubscription, SitemapURLSnapshot

admin.site.register(SitemapSubscription)
admin.site.register(SitemapURLSnapshot)
