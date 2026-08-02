"""URL routing for web."""

from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="web-dashboard"),
    path("org/switch/", views.switch_organization, name="web-switch-org"),
    path("urls/submit/", views.submit_url, name="web-submit-url"),
    path("urls/<str:public_id>/", views.asset_detail, name="web-asset-detail"),
    path("jobs/panel/", views.job_panel, name="web-job-panel"),
    path("incidents/", views.incidents_inbox, name="web-incidents"),
    path("incidents/<int:incident_id>/acknowledge/", views.acknowledge_incident, name="web-incident-ack"),
    path("monitors/", views.monitors_list, name="web-monitors"),
    path("monitors/<int:monitor_id>/toggle/", views.toggle_monitor, name="web-monitor-toggle"),
    path("short-links/", views.shortlinks_list, name="web-shortlinks"),
    path("short-links/<int:link_id>/disable/", views.disable_shortlink, name="web-shortlink-disable"),
    path("watchers/", views.feeds_list, name="web-watchers"),
    path("alerts/", views.alerts_list, name="web-alerts"),
    path("usage/", views.usage_dashboard, name="web-usage"),
]
