"""URL routing for customdomains."""

from django.urls import path

from . import views

app_name = "customdomains"

urlpatterns = [
    path("<str:short_code>/", views.redirect_via_custom_domain, name="customdomain-redirect"),
]
