"""Celery tasks for shortlinks."""

from celery import shared_task
from django.utils import timezone

from .models import ShortLink
from .services import invalidate_cache, record_click


@shared_task
def record_click_task(
    link_id: int, user_agent: str, ip: str, referrer: str, skip_increment: bool = False
) -> None:
    record_click(link_id, user_agent, ip, referrer, skip_increment=skip_increment)


@shared_task
def expire_short_links() -> int:
    now = timezone.now()
    due = ShortLink.objects.filter(status=ShortLink.Status.ACTIVE, expires_at__isnull=False, expires_at__lte=now)
    codes = list(due.values_list("short_code", flat=True))
    updated = due.update(status=ShortLink.Status.EXPIRED)
    for code in codes:
        invalidate_cache(code)
    return updated
