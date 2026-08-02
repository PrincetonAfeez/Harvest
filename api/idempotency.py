"""Idempotent request handling for mutating APIs."""

import hashlib
import json

from django.core.cache import cache

TTL = 86400
LOCK_TTL = 60


class IdempotencyBodyMismatch(Exception):
    """Same Idempotency-Key reused with a different request body."""


def idempotency_key(request) -> str | None:
    return request.headers.get("Idempotency-Key")


def _scope(request) -> str:
    # Namespace by method + path so the same key on different endpoints can't collide.
    raw = f"{request.method}:{request.path}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def body_hash(request) -> str:
    """Canonical body fingerprint for Stripe-style mismatch detection."""
    try:
        data = getattr(request, "data", None)
        if data is None:
            raw = request.body or b""
            if isinstance(raw, str):
                raw = raw.encode("utf-8")
            return hashlib.sha256(raw).hexdigest()[:32]
        payload = json.dumps(data, sort_keys=True, default=str, separators=(",", ":"))
    except Exception:  # noqa: BLE001
        payload = ""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _cache_key(organization_id: int, key: str, request) -> str:
    # Key by (org, scope, key) only — body hash is stored *inside* the entry.
    return f"idem:{organization_id}:{_scope(request)}:{key}"


def _lock_key(organization_id: int, key: str, request) -> str:
    return f"idemlock:{organization_id}:{_scope(request)}:{key}"


def get_cached(organization_id: int, key: str, request):
    entry = cache.get(_cache_key(organization_id, key, request))
    if entry is None:
        return None
    stored_hash = entry.get("body_hash")
    if stored_hash and stored_hash != body_hash(request):
        raise IdempotencyBodyMismatch("Idempotency-Key reused with a different request body.")
    return entry


def acquire_lock(organization_id: int, key: str, request) -> bool:
    """Single-flight: return True if this worker owns the in-flight request."""
    return cache.add(_lock_key(organization_id, key, request), "1", timeout=LOCK_TTL)


def release_lock(organization_id: int, key: str, request) -> None:
    cache.delete(_lock_key(organization_id, key, request))


def store(organization_id: int, key: str, status_code: int, data, request) -> None:
    cache.set(
        _cache_key(organization_id, key, request),
        {"status": status_code, "data": data, "body_hash": body_hash(request)},
        timeout=TTL,
    )
    release_lock(organization_id, key, request)
