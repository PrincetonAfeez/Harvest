"""Celery tasks for analytics."""

from celery import shared_task

from .services import rollup_clicks


@shared_task(name="analytics.tasks.rollup_clicks")
def rollup_clicks_task() -> int:
    return rollup_clicks()
