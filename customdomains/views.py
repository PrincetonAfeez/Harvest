"""HTTP views for customdomains."""

from shortlinks.redirect import perform_short_link_redirect

from .services import domain_for_host


def redirect_via_custom_domain(request, short_code: str):
    """Serve a short link over an organization's own custom domain.

    Resolves the request Host header to a verified CustomDomain, then reuses the
    shared shortlinks redirect helper while enforcing tenant match on organization_id.
    """
    from django.http import HttpResponseNotFound

    cd = domain_for_host(request.get_host())
    if cd is None:
        return HttpResponseNotFound("Unknown domain.")
    return perform_short_link_redirect(request, short_code, organization_id=cd.organization_id)
