"""HTTP views for heartbeats."""

from django.core.cache import cache
from django.http import HttpResponse, HttpResponseNotFound
from django.views.decorators.csrf import csrf_exempt

from harvest.netutils import client_ip

from .services import record_ping

# Soft rate limit: max pings per (token, IP) per minute (cache-backed).
_PING_RATE_LIMIT = 60
_PING_RATE_WINDOW = 60


def _ping_allowed(token: str, source_ip: str) -> bool:
    """Atomic add/incr keyed by token+IP (same path for known and unknown tokens)."""
    ip_part = (source_ip or "unknown").replace(":", "_")[:64]
    key = f"hb:rl:{token[:64]}:{ip_part}"
    added = cache.add(key, 1, timeout=_PING_RATE_WINDOW)
    if added:
        return True
    try:
        count = cache.incr(key)
    except ValueError:
        # Lost race / expired mid-window: re-seed without resetting a high counter if possible.
        if cache.add(key, 1, timeout=_PING_RATE_WINDOW):
            return True
        try:
            count = cache.incr(key)
        except ValueError:
            return True
        return count <= _PING_RATE_LIMIT
    return count <= _PING_RATE_LIMIT


@csrf_exempt
def ping(request, token):
    """Public dead-man's-switch ping endpoint. Accepts GET and HEAD."""
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotFound()
    source_ip = client_ip(request) or ""
    # Constant path: rate-limit first so unknown tokens are not an existence oracle.
    if not _ping_allowed(token, source_ip):
        return HttpResponse("rate limited", status=429)
    heartbeat = record_ping(token, source_ip=source_ip)
    if heartbeat is None:
        return HttpResponseNotFound()
    return HttpResponse("ok")
