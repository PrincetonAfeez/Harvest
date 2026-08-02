"""Celery tasks for monitoring."""

from celery import shared_task

from jobs.tasks import monitor_check

from . import services


@shared_task
def dispatch_due_monitor_checks() -> int:
    claimed = services.claim_due_monitors()
    for monitor_id, scheduled_time_iso in claimed:
        monitor_check.delay(monitor_id, scheduled_time_iso)
    return len(claimed)


@shared_task(name="monitoring.tasks.reap_stuck_monitors")
def reap_stuck_monitors() -> int:
    return services.reap_stuck_monitors()


@shared_task(name="monitoring.tasks.rollup_uptime")
def rollup_uptime() -> int:
    """Must run BEFORE the retention sweep deletes raw checks."""
    return services.rollup_uptime()
