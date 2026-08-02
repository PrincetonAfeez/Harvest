"""HTTP views for ops."""

import os

from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse


def healthz(request):
    return JsonResponse({"status": "ok", "version": os.environ.get("APP_VERSION", "dev")})


def readyz(request):
    checks = {}
    ok = True
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001 - readiness probe reports, never raises
        checks["database"] = f"error: {exc.__class__.__name__}"
        ok = False
    try:
        cache.set("readyz-probe", "1", timeout=5)
        checks["cache"] = "ok" if cache.get("readyz-probe") == "1" else "error"
        ok = ok and checks["cache"] == "ok"
    except Exception as exc:  # noqa: BLE001
        checks["cache"] = f"error: {exc.__class__.__name__}"
        ok = False
    return JsonResponse(
        {"status": "ready" if ok else "not-ready", "version": os.environ.get("APP_VERSION", "dev"), "checks": checks},
        status=200 if ok else 503,
    )
