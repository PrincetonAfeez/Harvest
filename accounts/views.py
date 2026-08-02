"""HTTP views for accounts."""

from django.contrib.auth.views import LoginView, PasswordResetView
from django.http import HttpResponse

from . import throttling

PASSWORD_RESET_LIMIT = 5
PASSWORD_RESET_WINDOW = 900  # 15 minutes


class ThrottledLoginView(LoginView):
    """Django's LoginView plus brute-force lockout (see accounts/throttling.py)."""

    template_name = "registration/login.html"

    def post(self, request, *args, **kwargs):
        username = request.POST.get("username", "")
        if throttling.is_locked(request, username):
            return HttpResponse(
                "Too many failed sign-in attempts. Try again later.",
                status=429,
                content_type="text/plain",
            )
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        throttling.clear(self.request, form.cleaned_data.get("username", ""))
        return super().form_valid(form)

    def form_invalid(self, form):
        throttling.record_failure(self.request, self.request.POST.get("username", ""))
        return super().form_invalid(form)


class ThrottledPasswordResetView(PasswordResetView):
    """Password-reset form with a per-IP email-send cap (abuse / mailbox flooding)."""

    def post(self, request, *args, **kwargs):
        if throttling.ip_rate_limited(
            request,
            scope="password-reset",
            limit=PASSWORD_RESET_LIMIT,
            window_seconds=PASSWORD_RESET_WINDOW,
        ):
            return HttpResponse(
                "Too many password reset requests. Try again later.",
                status=429,
                content_type="text/plain",
            )
        return super().post(request, *args, **kwargs)

