"""Unit tests for robots parsing and frontier requeue/reap."""
from datetime import timedelta

from django.utils import timezone

from crawler.models import CrawlJob, FrontierURL
from crawler.robots import parse_robots
from crawler.services import requeue_frontier
from crawler.tasks import reap_frontier


def test_robots_allow_and_deny():
    body = """
    User-agent: *
    Disallow: /private
    Allow: /private/ok
    Crawl-delay: 2.5

    User-agent: harvestbot
    Disallow: /admin
    """
    rules = parse_robots(body, user_agent="*")
    assert rules.allowed("https://ex.com/public") is True
    assert rules.allowed("https://ex.com/private/secret") is False
    assert rules.allowed("https://ex.com/private/ok") is True  # longer Allow wins
    assert rules.crawl_delay == 2.5

    harvest = parse_robots(body, user_agent="harvestbot")
    assert harvest.allowed("https://ex.com/admin") is False
    assert harvest.allowed("https://ex.com/private") is True  # agent-specific group has no /private rule

    empty = parse_robots("", user_agent="*")
    assert empty.allowed("https://ex.com/anything") is True
    assert empty.crawl_delay is None

    allow_all = parse_robots("User-agent: *\nDisallow:\n", user_agent="*")
    assert allow_all.allowed("https://ex.com/x") is True


def test_requeue_frontier_retries_and_stale(owner):
    user, org, ws = owner
    job = CrawlJob.objects.create(organization=org, workspace=ws, seed_url="https://crawl.example/")
    stale_cutoff = timezone.now() - timedelta(seconds=1000)
    retry_cutoff = timezone.now() - timedelta(seconds=90)

    retry = FrontierURL.objects.create(
        crawl_job=job, url="https://crawl.example/a", state=FrontierURL.State.RETRY_SCHEDULED
    )
    FrontierURL.objects.filter(id=retry.id).update(updated_at=retry_cutoff)

    stale = FrontierURL.objects.create(
        crawl_job=job, url="https://crawl.example/b", state=FrontierURL.State.IN_PROGRESS
    )
    FrontierURL.objects.filter(id=stale.id).update(updated_at=stale_cutoff)

    fresh = FrontierURL.objects.create(
        crawl_job=job, url="https://crawl.example/c", state=FrontierURL.State.IN_PROGRESS
    )

    n = requeue_frontier(job)
    assert n == 2
    retry.refresh_from_db()
    stale.refresh_from_db()
    fresh.refresh_from_db()
    assert retry.state == FrontierURL.State.PENDING
    assert stale.state == FrontierURL.State.PENDING
    assert fresh.state == FrontierURL.State.IN_PROGRESS


def test_reap_frontier_task(owner):
    user, org, ws = owner
    job = CrawlJob.objects.create(organization=org, workspace=ws, seed_url="https://crawl.example/")
    entry = FrontierURL.objects.create(
        crawl_job=job, url="https://crawl.example/z", state=FrontierURL.State.RETRY_SCHEDULED
    )
    FrontierURL.objects.filter(id=entry.id).update(
        updated_at=timezone.now() - timedelta(seconds=120)
    )
    assert reap_frontier.apply().get() >= 1
    entry.refresh_from_db()
    assert entry.state == FrontierURL.State.PENDING
