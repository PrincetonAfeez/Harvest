"""HTTP views for shortlinks."""

from django.http import HttpResponse, HttpResponseNotFound
from django.shortcuts import render
from django.views.decorators.csrf import csrf_protect

from accounts.throttling import ip_rate_limited

from .redirect import perform_short_link_redirect
from .services import report_abuse

_ABUSE_REPORT_LIMIT = 10
_ABUSE_REPORT_WINDOW = 3600  # 1 hour


def redirect_short_link(request, short_code: str):
    return perform_short_link_redirect(request, short_code)


@csrf_protect
def report_abuse_view(request, short_code: str):
    if request.method == "POST":
        if ip_rate_limited(
            request,
            scope="abuse-report",
            limit=_ABUSE_REPORT_LIMIT,
            window_seconds=_ABUSE_REPORT_WINDOW,
        ):
            return HttpResponse("rate limited", status=429)
        report = report_abuse(
            short_code,
            reason=request.POST.get("reason", ""),
            reporter_email=request.POST.get("email", ""),
        )
        if report is None:
            return HttpResponseNotFound("Unknown short link.")
        return HttpResponse("Abuse report received.")
    return render(request, "shortlinks/report.html", {"short_code": short_code})
