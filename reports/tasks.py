"""Celery tasks for reports."""

from celery import shared_task

from .services import claim_due_reports, run_report


@shared_task(name="reports.tasks.dispatch_due_reports")
def dispatch_due_reports() -> int:
    count = 0
    for report in claim_due_reports():
        run_report(report)
        count += 1
    return count
