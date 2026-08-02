"""URL routing for harvest."""

from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.permissions import AllowAny, IsAdminUser

from accounts.views import ThrottledLoginView, ThrottledPasswordResetView


class _GatedSpectacularAPIView(SpectacularAPIView):
    def get_permissions(self):
        if getattr(settings, "DEBUG", False):
            return [AllowAny()]
        return [IsAdminUser()]


class _GatedSpectacularSwaggerView(SpectacularSwaggerView):
    def get_permissions(self):
        if getattr(settings, "DEBUG", False):
            return [AllowAny()]
        return [IsAdminUser()]


urlpatterns = [
    path("admin/", admin.site.urls),
    # Brute-force-protected login / password-reset must shadow django.contrib.auth views.
    path("accounts/login/", ThrottledLoginView.as_view(), name="login"),
    path("accounts/password_reset/", ThrottledPasswordResetView.as_view(), name="password_reset"),
    path("accounts/", include("django.contrib.auth.urls")),
    path("", include("web.urls")),
    path("r/", include("shortlinks.public_urls")),
    path("hb/", include("heartbeats.urls")),
    path("status/", include("statuspages.urls")),
    path("support/", include("support.urls")),
    path("ops/", include("ops.urls")),
    # OpenAPI: open in DEBUG, staff-only otherwise.
    path("api/schema/", _GatedSpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", _GatedSpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/v1/", include("api.urls")),
]
