"""Feature flags — env-driven kill switches for safe rollout."""

from django.conf import settings


def flag_enabled(name: str, default: bool = True) -> bool:
    return bool(getattr(settings, "HARVEST_FEATURE_FLAGS", {}).get(name, default))


def all_flags() -> dict:
    return dict(getattr(settings, "HARVEST_FEATURE_FLAGS", {}))
