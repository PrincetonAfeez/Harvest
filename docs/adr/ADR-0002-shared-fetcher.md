# ADR-0002: Shared Fetcher Interface

All outbound HTTP(S) work uses `fetching.fetcher.Fetcher`. Views, API endpoints, and Celery tasks call services that route through this chokepoint so SSRF policy, response caps, redirects, and timing evidence are consistent.
