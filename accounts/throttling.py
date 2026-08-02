"""Brute-force protection for the session login surface."""

import logging

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger("harvest.auth")

MAX_ATTEMPTS = 10
LOCKOUT_SECONDS = 900  # 15 minutes


def _keys(request, username: str) -> list[str]:
    from harvest.netutils import client_ip

    ip = client_ip(request) or "unknown"
    keys = [f"login-throttle:ip:{ip}"]
    if username:
        keys.append(f"login-throttle:user:{username.strip().lower()}")
    return keys


def is_locked(request, username: str = "") -> bool:
    if not getattr(settings, "HARVEST_LOGIN_THROTTLE_ENABLED", True):
        return False
    return any((cache.get(k) or 0) >= MAX_ATTEMPTS for k in _keys(request, username))


def record_failure(request, username: str = "") -> None:
    for key in _keys(request, username):
        try:
            added = cache.add(key, 1, timeout=LOCKOUT_SECONDS)
            if not added:
                cache.incr(key)
        except ValueError:  # key expired between add and incr
            cache.set(key, 1, timeout=LOCKOUT_SECONDS)
    logger.warning("Failed login attempt for %r from %s", username, request.META.get("REMOTE_ADDR", ""))


def clear(request, username: str = "") -> None:
    for key in _keys(request, username):
        cache.delete(key)


def ip_rate_limited(request, *, scope: str, limit: int, window_seconds: int) -> bool:
    """Increment a per-IP counter; return True when the caller should be rejected."""
    from harvest.netutils import client_ip

    if limit <= 0:
        return False
    ip = client_ip(request) or "unknown"
    key = f"{scope}:ip:{ip}"
    try:
        added = cache.add(key, 1, timeout=window_seconds)
        if not added:
            count = cache.incr(key)
        else:
            count = 1
    except ValueError:
        cache.set(key, 1, timeout=window_seconds)
        count = 1
    return count > limit

