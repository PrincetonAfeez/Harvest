"""URL routing for statuspages."""

from django.urls import path

from . import views

urlpatterns = [
    path("<slug:slug>/", views.public_status_page, name="statuspage-public"),
    path("<slug:slug>/badge.svg", views.status_badge, name="statuspage-badge"),
]
