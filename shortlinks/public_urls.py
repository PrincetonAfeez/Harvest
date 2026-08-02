"""Public short-link URL routes."""

from django.urls import path

from . import views

urlpatterns = [
    path("<str:short_code>/report/", views.report_abuse_view, name="shortlink-report"),
    path("<str:short_code>/", views.redirect_short_link, name="shortlink-redirect"),
]
