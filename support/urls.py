"""URL routing for support."""

from django.urls import path

from . import views

urlpatterns = [
    path("", views.console, name="support-console"),
    path("monitors/<int:monitor_id>/pause/", views.pause_monitor, name="support-pause-monitor"),
    path("monitors/<int:monitor_id>/resume/", views.resume_monitor, name="support-resume-monitor"),
    path("jobs/<int:job_id>/retry/", views.retry_job, name="support-retry-job"),
    path("organizations/<int:organization_id>/suspend/", views.suspend_organization, name="support-suspend-org"),
    path("organizations/<int:organization_id>/unsuspend/", views.unsuspend_organization, name="support-unsuspend-org"),
    path("short-links/<int:link_id>/takedown/", views.takedown_short_link, name="support-takedown-shortlink"),
]
