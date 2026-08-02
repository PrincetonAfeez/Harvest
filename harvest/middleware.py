"""Django middleware components."""

import uuid

from django.conf import settings


class ContentSecurityPolicyMiddleware:
    """Defence-in-depth against XSS on top of Django's template autoescaping.

    The UI is server-rendered and ships no third-party scripts (htmx is vendored
    into static/), so a strict self-only policy holds without 'unsafe-inline'
    for scripts. Public pages (status page, interstitial) get the same policy.
    """

    DEFAULT_POLICY = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "object-src 'none'"
    )

    def __init__(self, get_response):
        self.get_response = get_response
        self.policy = getattr(settings, "HARVEST_CSP_POLICY", self.DEFAULT_POLICY)

    def __call__(self, request):
        response = self.get_response(request)
        response.setdefault("Content-Security-Policy", self.policy)
        response.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response


class CustomDomainMiddleware:
    """Route requests whose Host is a verified customer custom domain to the
    short-link redirect urlconf, so `go.acme.com/abc` resolves that org's link."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        host = request.get_host().split(":")[0].lower()
        # nosec B104 - these are hostnames we COMPARE the Host header against to
        # skip custom-domain routing; nothing binds a socket here.
        default_hosts = {"localhost", "127.0.0.1", "web", "0.0.0.0", "testserver"}  # nosec B104
        if host not in default_hosts:
            try:
                from customdomains.services import domain_for_host

                if domain_for_host(host) is not None:
                    request.urlconf = "customdomains.urls"
            except Exception:  # noqa: BLE001 - never break routing on lookup failure
                pass
        return self.get_response(request)


class RequestIDMiddleware:
    """Attach an X-Request-ID to every request/response for traceability."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from harvest.logging_utils import set_request_id

        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.request_id = request_id
        set_request_id(request_id)
        response = self.get_response(request)
        response["X-Request-ID"] = request_id
        return response
