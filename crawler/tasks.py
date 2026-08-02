"""Celery tasks for crawler."""

from celery import shared_task

from .services import requeue_frontier, run_crawl


@shared_task(bind=True)
def crawl_site(self, job_id: int) -> None:
    run_crawl(job_id)


@shared_task(name="crawler.tasks.reap_frontier")
def reap_frontier() -> int:
    return requeue_frontier()
