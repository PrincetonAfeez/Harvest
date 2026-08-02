"""Django admin registrations for feeds."""

from django.contrib import admin

from .models import FeedItem, FeedSubscription

admin.site.register(FeedSubscription)
admin.site.register(FeedItem)
