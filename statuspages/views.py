"""Public, unauthenticated status pages and embeddable SVG badges."""
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render

from .models import StatusPage
from .services import page_summary

# Overall status -> badge fill colour.
_BADGE_COLORS = {
    "operational": "#2ea44f",  # green
    "degraded": "#dbab09",     # amber
    "down": "#d73a49",         # red
    "unknown": "#9e9e9e",      # grey
}


def public_status_page(request, slug):
    page = get_object_or_404(StatusPage, slug=slug, is_public=True)
    return render(request, "statuspages/public.html", page_summary(page))


def _badge_svg(label: str, value: str, color: str) -> str:
    """Build a shields.io-style badge SVG by hand (no external dependencies)."""

    def _width(text: str) -> int:
        # Rough monospace-ish estimate: ~7px per glyph plus side padding.
        return len(text) * 7 + 20

    label_w = _width(label)
    value_w = _width(value)
    total_w = label_w + value_w
    label_mid = label_w / 2
    value_mid = label_w + value_w / 2

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="20" '
        f'role="img" aria-label="{label}: {value}">'
        f'<title>{label}: {value}</title>'
        f'<rect width="{total_w}" height="20" rx="3" fill="#555"/>'
        f'<rect x="{label_w}" width="{value_w}" height="20" rx="3" fill="{color}"/>'
        f'<rect x="{label_w}" width="4" height="20" fill="{color}"/>'
        f'<g fill="#fff" text-anchor="middle" '
        f'font-family="DejaVu Sans,Verdana,Geneva,sans-serif" font-size="11">'
        f'<text x="{label_mid}" y="14">{label}</text>'
        f'<text x="{value_mid}" y="14">{value}</text>'
        f'</g></svg>'
    )


def status_badge(request, slug):
    page = get_object_or_404(StatusPage, slug=slug, is_public=True)
    summary = page_summary(page)
    overall = summary["overall_status"]
    color = _BADGE_COLORS.get(overall, _BADGE_COLORS["unknown"])
    svg = _badge_svg("status", overall, color)
    response = HttpResponse(svg, content_type="image/svg+xml")
    # Badges are embedded remotely; let intermediaries cache briefly.
    response["Cache-Control"] = "max-age=60, public"
    return response
