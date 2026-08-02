"""Celery tasks for heartbeats."""

from celery import shared_task

from .services import check_overdue_heartbeats


@shared_task(name="heartbeats.tasks.check_heartbeats")
def check_heartbeats() -> int:
    return check_overdue_heartbeats()
