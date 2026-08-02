"""URL routing for heartbeats."""

from django.urls import path

from . import views

urlpatterns = [
    path("<str:token>/", views.ping, name="heartbeat-ping"),
]
