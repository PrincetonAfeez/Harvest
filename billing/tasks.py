"""Celery tasks for billing."""

from celery import shared_task

from harvest.flags import flag_enabled

from . import services


@shared_task(name="billing.tasks.run_billing_cycle")
def run_billing_cycle() -> int:
    if not flag_enabled("billing"):
        return 0
    return services.run_billing_cycle()


@shared_task(name="billing.tasks.retry_past_due")
def retry_past_due() -> int:
    if not flag_enabled("billing"):
        return 0
    return services.retry_past_due()


@shared_task(name="billing.tasks.reap_stuck_charging")
def reap_stuck_charging() -> int:
    if not flag_enabled("billing"):
        return 0
    return services.reap_stuck_charging()
