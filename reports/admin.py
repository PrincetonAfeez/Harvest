"""Django admin registrations for reports."""

from django.contrib import admin

from .models import ReportRun, ScheduledReport

admin.site.register(ScheduledReport)
admin.site.register(ReportRun)
