"""Django admin registrations for jobs."""

from django.contrib import admin

from .models import JobRun

admin.site.register(JobRun)
