"""Celery tasks for alerts."""

from celery import shared_task

from .services import retry_failed_deliveries


@shared_task(name="alerts.tasks.retry_failed_alert_deliveries")
def retry_failed_alert_deliveries() -> int:
    return retry_failed_deliveries()
