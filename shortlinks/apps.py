"""Django AppConfig for URL shortener and click analytics."""

from django.apps import AppConfig


def _invalidate_shortlink_cache(sender, instance, **kwargs):
    from django.core.cache import cache

    cache.delete(f"shortlink:{instance.short_code}")


class ShortlinksConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "shortlinks"

    def ready(self) -> None:
        from django.db.models.signals import post_delete, post_save

        from .models import ShortLink

        post_save.connect(_invalidate_shortlink_cache, sender=ShortLink, dispatch_uid="shortlink_cache_save", weak=False)
        post_delete.connect(_invalidate_shortlink_cache, sender=ShortLink, dispatch_uid="shortlink_cache_delete", weak=False)
