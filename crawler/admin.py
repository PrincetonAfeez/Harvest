"""Django admin registrations for crawler."""

from django.contrib import admin

from .models import CrawlJob, FrontierURL, RobotsCache


@admin.register(CrawlJob)
class CrawlJobAdmin(admin.ModelAdmin):
    list_display = ("id", "organization", "seed_url", "status", "pages_fetched")
    list_filter = ("status",)


@admin.register(FrontierURL)
class FrontierURLAdmin(admin.ModelAdmin):
    list_display = ("id", "crawl_job", "url", "depth", "state", "skip_reason")
    list_filter = ("state",)


admin.site.register(RobotsCache)
