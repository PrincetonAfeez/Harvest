"""Domain services for crawler."""

import time
from urllib.parse import urljoin, urlsplit

from django.db import IntegrityError
from django.utils import timezone

from fetching.fetcher import Fetcher, FetchNetworkError, FetchPolicy, FetchPolicyError
from metadata.services import MetadataHTMLParser
from urls.normalization import registered_domain_for

from .models import CrawlJob, FrontierURL, RobotsCache
from .robots import parse_robots

ROBOTS_TTL_SECONDS = 3600
DEFAULT_CRAWL_DELAY = 1.0
MAX_CRAWL_DELAY = 30.0


def _politeness_wait(host: str, last_access: dict, delay: float) -> None:
    """Per-domain rate limiting: wait out the remaining crawl delay for this host."""
    delay = min(max(delay, 0.0), MAX_CRAWL_DELAY)
    previous = last_access.get(host)
    if previous is not None:
        elapsed = time.monotonic() - previous
        if elapsed < delay:
            time.sleep(delay - elapsed)
    last_access[host] = time.monotonic()


def enqueue_seed(job: CrawlJob) -> None:
    FrontierURL.objects.get_or_create(
        crawl_job=job, url=job.seed_url, defaults={"depth": 0, "state": FrontierURL.State.PENDING}
    )


def _robots_for(authority: str, scheme: str, user_agent: str):
    # `authority` is host[:port] — robots.txt must be fetched from the same
    # host AND port, otherwise a non-standard-port site's robots is ignored.
    now = timezone.now()
    cached = RobotsCache.objects.filter(host=authority, expires_at__gt=now).first()
    if cached is None:
        body = ""
        try:
            result = Fetcher().fetch(f"{scheme}://{authority}/robots.txt", FetchPolicy(read_timeout=10.0))
            if result.status_code == 200:
                body = result.body.decode("utf-8", errors="replace")
        except (FetchPolicyError, FetchNetworkError):
            body = ""
        cached, _ = RobotsCache.objects.update_or_create(
            host=authority,
            defaults={"body": body, "fetched_at": now, "expires_at": now + timezone.timedelta(seconds=ROBOTS_TTL_SECONDS)},
        )
    return parse_robots(cached.body, user_agent)


def _skip(entry: FrontierURL, reason: str) -> None:
    entry.state = FrontierURL.State.SKIPPED
    entry.skip_reason = reason
    entry.save(update_fields=["state", "skip_reason", "updated_at"])


STALE_IN_PROGRESS_SECONDS = 900
RETRY_REQUEUE_SECONDS = 60


def requeue_frontier(job: CrawlJob | None = None) -> int:
    """Move RETRY_SCHEDULED and stale IN_PROGRESS rows back to PENDING."""
    now = timezone.now()
    qs = FrontierURL.objects.all()
    if job is not None:
        qs = qs.filter(crawl_job=job)
    retry_n = qs.filter(
        state=FrontierURL.State.RETRY_SCHEDULED,
        updated_at__lte=now - timezone.timedelta(seconds=RETRY_REQUEUE_SECONDS),
    ).update(state=FrontierURL.State.PENDING)
    stale_n = qs.filter(
        state=FrontierURL.State.IN_PROGRESS,
        updated_at__lte=now - timezone.timedelta(seconds=STALE_IN_PROGRESS_SECONDS),
    ).update(state=FrontierURL.State.PENDING)
    return retry_n + stale_n


def run_crawl(job_id: int) -> CrawlJob:
    from harvest.flags import flag_enabled

    if not flag_enabled("crawler"):
        job = CrawlJob.objects.get(id=job_id)
        job.status = CrawlJob.Status.PAUSED
        job.save(update_fields=["status", "updated_at"])
        return job
    job = CrawlJob.objects.get(id=job_id)
    job.status = CrawlJob.Status.RUNNING
    job.started_at = job.started_at or timezone.now()
    job.save(update_fields=["status", "started_at", "updated_at"])
    enqueue_seed(job)
    requeue_frontier(job)

    seed_domain = registered_domain_for(urlsplit(job.seed_url).hostname or "")
    last_access: dict[str, float] = {}

    while job.pages_fetched < job.max_pages and job.bytes_fetched < job.max_bytes:
        from django.db import transaction

        with transaction.atomic():
            entry = (
                FrontierURL.objects.select_for_update(skip_locked=True)
                .filter(crawl_job=job, state=FrontierURL.State.PENDING)
                .order_by("depth", "id")
                .first()
            )
            if entry is None:
                break
            entry.state = FrontierURL.State.IN_PROGRESS
            entry.save(update_fields=["state", "updated_at"])

        parts = urlsplit(entry.url)
        if parts.scheme not in {"http", "https"}:
            _skip(entry, "unsupported_scheme")
            continue
        if entry.depth > job.max_depth:
            _skip(entry, "too_deep")
            continue
        if registered_domain_for(parts.hostname or "") != seed_domain:
            _skip(entry, "off_domain")
            continue

        robots = _robots_for(parts.netloc, parts.scheme, job.user_agent)
        if not robots.allowed(entry.url):
            _skip(entry, "robots_disallowed")
            continue

        # Politeness: honor robots Crawl-delay (or a default) per host.
        _politeness_wait(parts.netloc, last_access, robots.crawl_delay or DEFAULT_CRAWL_DELAY)

        try:
            result = Fetcher().fetch(entry.url, FetchPolicy(user_agent=job.user_agent, read_timeout=10.0))
        except FetchPolicyError:
            _skip(entry, "ssrf_blocked")
            continue
        except FetchNetworkError:
            entry.state = FrontierURL.State.FAILED
            entry.save(update_fields=["state", "updated_at"])
            continue

        entry.status_code = result.status_code
        # Respect Retry-After on throttling responses by delaying subsequent hits.
        if result.status_code in {429, 503}:
            retry_after = result.response_headers.get("retry-after", "")
            if retry_after.isdigit():
                last_access[parts.hostname] = time.monotonic() + min(float(retry_after), MAX_CRAWL_DELAY)
            entry.state = FrontierURL.State.RETRY_SCHEDULED
            entry.save(update_fields=["state", "status_code", "updated_at"])
            continue
        if "html" not in result.content_type:
            _skip(entry, "non_html")
            continue

        entry.state = FrontierURL.State.FETCHED
        entry.save(update_fields=["state", "status_code", "updated_at"])
        job.pages_fetched += 1
        job.bytes_fetched += result.content_length or len(result.body)

        parser = MetadataHTMLParser()
        parser.feed(result.body.decode("utf-8", errors="replace"))
        for href in parser.links:
            target = urljoin(entry.url, href)
            if urlsplit(target).scheme not in {"http", "https"}:
                continue
            try:
                FrontierURL.objects.create(
                    crawl_job=job, url=target, depth=entry.depth + 1,
                    state=FrontierURL.State.PENDING, discovered_from=entry.url,
                )
            except IntegrityError:
                continue  # already seen

    job.status = CrawlJob.Status.COMPLETED
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "finished_at", "pages_fetched", "bytes_fetched", "updated_at"])
    return job
