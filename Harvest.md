# Harvest App — URL Intelligence & Monitoring Platform (Enterprise-Grade v3)

**Type:** Standalone full-product build. No MVP framing. No dependency on, and no reuse by, any other project. Scoped as if it is the only product being built.

**One-line:** Harvest is a production-ready Django + HTMX URL intelligence platform where every URL becomes a tracked asset that can be shortened, fetched, scraped, enriched, monitored, redirect-traced, health-checked, and watched through RSS/feed and sitemap sources — with a first-class API, background workers, multi-tenant workspaces, safe outbound-request policy, alerts, and operational support tooling.

**Register:** Mastery of Python and system architecture. Enterprise-grade, production-ready, go-to-market SaaS product.

**Stack constraint:** Entire app in the Python ecosystem. Web layer is Django + HTMX. API layer uses Django REST Framework. Background jobs use Python workers. No JavaScript SPA. No separate frontend app. No browser-extension requirement. No WebSockets; status updates use HTMX polling.

**Product thesis:** Harvest is not seven tools bolted together. It is one URL intelligence platform. The central product object is a `URLAsset`. Every feature enriches, monitors, distributes, analyzes, or alerts on the state of a URL.

> **What is new in v3 (safety-internals + scale pass).** Scope is *not* reduced. The first-order architecture — `URLAsset` aggregate, single `Fetcher` chokepoint, immutable snapshots, `on_commit`/dead-letter jobs, outbox, tenant isolation — is right and untouched. v3 hardens the two things that define whether the product is safe and whether it works at scale, plus the abuse surface unique to a shortener:
> - **SSRF is TOCTOU-safe (§6):** resolve once → validate *all* resolved IPs (IPv4 + IPv6, incl. IPv4-mapped/unique-local) → **connect to the pinned validated IP** (never re-resolve at connect), re-validated and re-pinned at every redirect hop. Closes DNS-rebinding. (ADR-0013)
> - **Recurring checks are a due-time dispatcher, not Celery Beat entries (§14a):** `next_check_at` claim-and-advance, fire-once catch-up, per-monitor no-overlap guard, jitter against thundering herd, and per-tenant scheduling fairness. (ADR-0014)
> - **Outbound-redirect abuse is first-class (§7a):** destination screening at creation *and* click time, interstitial for flagged/new links, link-creation rate limits, abuse reporting + takedown; the public redirect endpoint is treated as its own cache-friendly, bot-filtered surface. (ADR-0015)
> - **Change detection canonicalizes before hashing (§8):** volatile regions stripped, meaningful content/fields extracted, optional watched-region selection — so watchers detect meaningful change instead of firing every poll; aged-out feed items are distinguished from genuine removals. (ADR-0016)
> - **Check results carry occurrence identity (§10):** `(monitor, scheduled_time)` uniqueness so at-least-once redelivery cannot double-count uptime. Plus failure attribution (our-side vs target-side), redirect hot-path caching, and comparison-baseline retention past raw-body expiry.

---

## 1. Product Shape & Locked Decisions

| # | Area | Decision |
|---|---|---|
| 1 | Product | Multi-tenant URL intelligence and monitoring SaaS. |
| 2 | Central aggregate | `URLAsset` is the core domain object. Short links, metadata, health checks, redirect traces, feed discoveries, sitemap entries, alerts, and scrape snapshots all attach to URL assets. |
| 3 | Web layer | Django templates + HTMX for operational workflows. No SPA. |
| 4 | API layer | Django REST Framework under `/api/v1/`, OpenAPI schema, organization-scoped API keys, cursor pagination, stable errors. |
| 5 | Background jobs | Celery + Redis for fetch, extraction, monitoring, tracing, scraping, feed polling, sitemap polling, alert delivery, cleanup, and scheduled checks. |
| 6 | Storage | PostgreSQL as system of record. Object storage for larger HTML snapshots, extracted artifacts, and exports when needed. |
| 7 | Fetching | All outbound HTTP(S) requests go through one SSRF-safe `Fetcher` interface. No ad hoc `requests.get()` in views, jobs, or services. |
| 8 | Safety | Default-deny unsafe URL behavior: private/internal IP blocking, redirect revalidation, timeouts, size caps, scheme allowlist, and per-organization quotas. |
| 9 | Crawling | Polite crawling by default for crawl-like jobs: robots.txt, per-domain rate limits, crawl budgets, hop limits, and explicit skip reasons. |
| 10 | Monitoring | URL health checks and uptime incidents are first-class. |
| 11 | Shortener | Short links are one module of the platform and reference `URLAsset`, rather than duplicating destination intelligence. |
| 12 | Feed/sitemap watching | RSS/Atom feeds and XML sitemaps are watched through scheduled jobs and snapshot diffs. |
| 13 | Product boundary | Full product scope. No MVP language. Explicit non-goals are product boundaries, not shortcuts. |
| 14 | SSRF pinning | The fetcher resolves once, validates **all** resolved IPs (IPv4 + IPv6), and connects to the **pinned validated IP** — never re-resolving at connect — re-validated and re-pinned at every redirect hop. DNS rebinding / TOCTOU is closed by construction. |
| 15 | Recurring scheduling | Recurring checks run through a **due-time dispatcher** (`next_check_at` claim-and-advance), not per-entity Celery Beat entries. Missed ticks fire once (no stacking); per-monitor no-overlap guard; jitter; per-tenant fairness. |
| 16 | Outbound-redirect safety | The shortener is treated as an abuse surface equal to inbound SSRF: destination screening at creation and click time, interstitial for flagged/new links, creation rate limits, and abuse-report + takedown. |
| 17 | Change detection | Meaningful-change detection canonicalizes content before hashing (strip volatile regions, extract meaningful fields, optional watched-region). Raw-byte hashing is never the change signal. |
| 18 | Occurrence identity | Check/poll results are keyed by `(monitor/subscription, scheduled_time)` so at-least-once job redelivery produces exactly one result and cannot skew uptime/history. |

---

## 2. The Capstone Cruxes

Harvest demonstrates mastery through seven connected systems problems:

1. **Unified URL intelligence model** — every subsystem hangs off `URLAsset`, preventing duplicated URL strings and fragmented state.
2. **Safe outbound networking** — arbitrary user-submitted URLs are dangerous; SSRF defense, redirects, DNS/IP validation, response caps, and crawler politeness are core requirements.
3. **Background job architecture** — slow, failure-prone network work runs outside web requests through idempotent, retryable, observable jobs.
4. **Snapshot-based intelligence** — metadata, content hashes, redirect traces, health checks, feed items, and sitemap states are timestamped evidence, not mutable guesses.
5. **Monitoring and incident lifecycle** — URL health changes create incidents and alerts with suppression, recovery detection, and audit history.
6. **Short-link protocol correctness** — redirects must handle HTTP status semantics, `Location`, 404/410, expiry, click limits, custom aliases, and analytics.
7. **API + HTMX parity** — the web UI and API share the same services, permission checks, quotas, and domain invariants.

---

## 3. Actors, Tenancy & Roles

### Platform level

**Platform Admin** provisions organizations, manages support access, views system health, investigates abuse, and can suspend organizations. Platform Admins do not silently mutate customer URL data without an audited reason.

### Organization level

Harvest is multi-tenant.

**Organization** — billing/security/admin boundary.

**Workspace** — project/client/team boundary inside an organization.

**Membership roles:**

| Role | Can do |
|---|---|
| Owner | Manage organization settings, members, API keys, quotas, alert channels, all workspaces. |
| Admin | Manage workspaces, URL assets, monitors, alerts, short links, feeds, sitemaps, and team members except Owners. |
| Analyst | Create/analyze URLs, run traces, configure monitors and watchers, acknowledge incidents. |
| Viewer | Read dashboards, URL intelligence, incidents, reports, and exports. Cannot mutate monitoring or link state. |
| Auditor | Read-only access to audit logs, exports, incidents, and historical snapshots. |

**Tenant rule:** every customer-owned row includes `organization_id` and, where appropriate, `workspace_id`. Web, API, jobs, admin actions, exports, and alert delivery all enforce organization scoping.

---

## 4. Core Domain Model

### 4.1 URLAsset

`URLAsset` is the central aggregate.

Suggested fields:

- `id`, `public_id`
- `organization`, `workspace`
- `original_url`
- `normalized_url`
- `canonical_url` when discovered
- `scheme`, `hostname`, `registered_domain`, `port`, `path`, `query_hash`
- `status`: `active`, `paused`, `archived`, `blocked`, `deleted`
- `risk_flags`: SSRF blocked, private IP blocked, malware-suspect, excessive redirects, TLS problem, robots blocked, unsupported content type
- `first_seen_at`, `last_seen_at`
- `created_by`, `created_at`, `updated_at`

**Normalization rules:** lowercase scheme/host, strip fragments, normalize default ports, normalize path dot segments, apply safe query normalization where configured, preserve original URL for display/audit.

### 4.2 Attached intelligence objects

- `FetchSnapshot`
- `MetadataSnapshot`
- `ContentSnapshot`
- `RedirectTrace`
- `RedirectHop`
- `HealthMonitor`
- `MonitorCheck`
- `Incident`
- `ShortLink`
- `ClickEvent`
- `FeedSubscription`
- `FeedItem`
- `SitemapSubscription`
- `SitemapURLSnapshot`
- `AlertRule`
- `AlertDelivery`
- `JobRun`
- `DomainPolicy`
- `UsageLedger`
- `QuotaPolicy` / `QuotaExceeded` (quota decisions are service-layer, not a persisted model)
- `DomainEvent`
- `OutboxEvent`
- `AuditEvent`

---

## 5. Application Architecture

Recommended Django apps:

- `accounts` — users, auth, organization memberships, roles, invitations.
- `organizations` — organizations, workspaces, settings, API keys, quotas.
- `urls` — URL assets, normalization, canonicalization, ownership, risk flags.
- `fetching` — SSRF-safe fetcher interface, fetch policies, fetch snapshots, DNS/IP checks.
- `metadata` — metadata/content extraction, content snapshots, change detection.
- `redirects` — redirect tracing, redirect hops, loop detection, downgrade detection.
- `shortlinks` — short-code generation, redirect views, click analytics, lifecycle states.
- `monitoring` — health monitors, monitor checks, incidents, uptime reports.
- `feeds` — RSS/Atom watchers, feed items, feed diffing.
- `sitemaps` — sitemap subscriptions, URL snapshots, sitemap diffing.
- `crawler` — crawl frontier, robots cache, link extraction, crawl policies.
- `alerts` — alert rules, alert routing, deliveries, notification templates.
- `jobs` — job orchestration models, Celery task registry, job status views.
- `api` — DRF serializers, permissions, throttles, OpenAPI schema.
- `audit` — append-only audit events, support-visible timelines.
- `support` — internal support console, diagnostics, safe admin tools.
- `ops` — health checks, metrics, management commands, cleanup jobs.

### Layering rules

- Views and HTMX endpoints call application services, not network libraries or model mutation logic directly.
- DRF endpoints call the same services as the web UI.
- Celery jobs call the same domain services as manual web/API actions.
- Fetching is only done through the shared `Fetcher` interface.
- Quota and SSRF policy checks happen before any outbound request.
- Tenant checks happen in services/querysets and are tested for every surface.
- Snapshots are immutable evidence; current state is derived from latest relevant snapshot or cached summary fields maintained by services.

---

## 6. SSRF-Safe Fetcher Interface

The fetcher is the product's most security-sensitive component.

```python
Fetcher.fetch(url: str, policy: FetchPolicy) -> FetchResult
```

### FetchPolicy

- allowed schemes: `http`, `https`
- blocked private/internal IP ranges
- redirect hop limit
- connect timeout
- read timeout
- total timeout
- max response bytes
- allowed content types
- blocked content types
- whether to fetch body or headers only
- robots mode: obey, ignore for owner-verified URLs, or block on unknown
- per-domain delay
- user agent
- TLS verification policy
- DNS re-resolution behavior

### FetchResult

- requested URL
- final URL
- status code
- response headers
- body storage reference or body preview
- content type
- content length
- body hash
- redirect chain
- DNS resolution info
- resolved IP class/result
- timing breakdown: DNS, connect, TLS, TTFB, body read, total
- TLS summary when available
- robots decision
- failure category
- failure detail for internal logs only

### SSRF protections

- Reject unsupported schemes.
- **Resolve once, validate, then pin.** Resolve the hostname a single time; validate **every** returned address (A and AAAA); then **connect directly to a validated IP** (open the socket to the pinned IP, setting the correct `Host` header and TLS SNI). The HTTP client never performs a second, unvalidated DNS resolution. This closes the DNS-rebinding / time-of-check-to-time-of-use bypass, where "resolve before connecting" is defeated because the client re-resolves at connect time to a private IP.
- **Validate all resolved IPs, not just the first** — multi-record round-robin (one public, one private) is an evasion.
- **IPv6-aware blocking** — block loopback (`::1`), link-local (`fe80::/10`), unique-local (`fc00::/7`), and **IPv4-mapped IPv6** (`::ffff:127.0.0.1`, `::ffff:169.254.169.254`) which bypass naive IPv4-only checks. Block IPv4 localhost, loopback, link-local, private, multicast, and cloud metadata (`169.254.169.254`, `fd00:ec2::254`).
- **Re-resolve, re-validate, and re-pin at every redirect hop** — a public URL that redirects to an internal one is the most common real bypass; each hop is a fresh resolve-validate-pin.
- Cap redirects.
- Cap response size (enforced during streaming read, not just via `Content-Length`, which can lie).
- Enforce connect/read/total timeouts.
- Do not send customer secrets, cookies, or auth headers to fetched URLs.
- Do not follow redirects to unsafe targets.
- Log SSRF blocks as security events.
- Default to no worker network egress except outbound HTTP(S) governed by the fetcher.

---

## 7. URL Shortener Module

Short links are powered by the same URL intelligence core.

### ShortLink

- organization, workspace
- `url_asset`
- `short_code`
- optional custom alias
- destination URL snapshot
- redirect status: 301, 302, 307, 308 where allowed
- status: active, disabled, expired, deleted
- expires_at
- max_clicks
- password/interstitial requirement if enabled
- created_by, created_at, updated_at

### Redirect semantics

- Unknown code → 404.
- Expired/disabled/deleted code → 410 where appropriate.
- Default tracked redirect → 302.
- Permanent redirect options must document cache implications.
- `Location` header is required and tested.
- HEAD requests behave correctly.
- Self-referential and obvious loop links are blocked.
- Destination changes are audited.
- Click events are recorded asynchronously where possible to protect redirect latency.

### Encoding/collision behavior

- Base62/random-token codec interface.
- Custom aliases.
- Database unique constraint is the source of truth.
- Collision retry with bounded attempts.
- Integrity-error handling for concurrent creation races.
- Reserved routes protected.
- Optional custom domains are supported through domain configuration, DNS ownership verification, and tenant-safe routing.

### 7a. Outbound-redirect abuse & the public redirect surface

Harvest is simultaneously an SSRF *target* (inbound fetch) and an open-redirect *risk* (outbound redirect). A shortener on a reputable domain is a favorite phishing/malware laundering tool (`harvest.app/abc → evil.example`), so outbound-redirect safety is first-class, equal in seriousness to inbound SSRF.

**Abuse controls:**
- **Destination screening at creation and at click time.** A destination clean when shortened can turn malicious later, so it is re-screened against a denylist / safe-browsing-style feed on the click path (cheaply, cache-backed), not only at creation.
- **Interstitial / warning page** for flagged links and for very-new links below a trust threshold, rather than a silent redirect.
- **Link-creation rate limits** (not just click limits), to blunt bulk-phishing campaigns.
- **Abuse-report path + fast takedown**: any short link can be reported; flagged links can be disabled (→ 410) immediately, audited.
- Self-referential and Harvest-domain-loop destinations are blocked.

**The public redirect endpoint is its own surface**, distinct from the DRF/HTMX app:
- Unauthenticated, high-volume, cache-friendly. The `short_code → destination` resolution is served from cache (O(1)), not a synchronous Postgres read-plus-write.
- **Click events are buffered/batched asynchronously** off the redirect hot path (fire an event; aggregate later) so redirect latency is protected.
- **Bot / link-preview traffic is filtered** out of click analytics (crawlers, Slack/iMessage/Discord unfurlers, security scanners) so reported click counts are not inflated.
- Redirect status semantics (§7) still apply; screening/interstitial decisions are made before the `Location` is emitted.

---

## 8. Metadata & Content Extraction

### MetadataSnapshot

Captured from fetched HTML or supported content:

- title
- meta description
- canonical URL
- Open Graph fields
- Twitter card fields
- h1/h2 headings
- language
- favicon URL
- content type
- content length
- response status
- content hash
- extracted_at
- extractor version

### ContentSnapshot

- HTML hash
- text hash
- text preview
- word count
- heading counts
- internal/external link counts
- extracted links
- extraction quality flags
- optional `object_storage_key` field (seam; object storage not yet integrated — bodies live in Postgres today)

### Change detection

**Canonicalize before hashing.** Real pages change raw bytes on nearly every fetch (CSRF tokens, timestamps, "3 minutes ago," rotating ads, view counters, session ids), so hashing the raw response would flag a "change" every poll and drown the product in false alerts. The change signal is computed over a **canonical form**: extract the meaningful content and fields, normalize whitespace, strip or ignore known-volatile regions, and support **optional watched-region selection** (watch a specific part of a page/field). Raw-byte hashing is never the change signal.

Detect and record:

- title changed
- meta description changed
- canonical changed
- Open Graph image changed
- content hash changed (over the canonical form)
- HTTP status changed
- content type changed
- significant text changed

Each change can trigger alerts if a rule exists. The canonical comparison key is retained past raw-body expiry (§20) so a diff never fails because its baseline was cleaned up.

---

## 9. Redirect & Link Analyzer

### RedirectTrace

- URL asset
- requested URL
- final URL
- status: completed, failed, loop, blocked, timeout
- hop count
- total duration
- trace version
- created_at

### RedirectHop

- sequence number
- source URL
- status code
- `Location` value
- resolved target URL
- hostname/domain
- timing
- risk flags

### Analyzer detections

- redirect loop
- excessive hops
- cross-domain redirect
- HTTP → HTTPS upgrade
- HTTPS → HTTP downgrade
- canonical destination changed
- tracking parameters present
- broken intermediate hop
- redirect to blocked/private IP
- redirect to unsupported scheme

---

## 10. Link Health & Uptime Monitoring

### HealthMonitor

- URL asset
- check interval
- method: HEAD or GET
- expected status range
- expected final host/domain, if configured
- timeout policy
- response size cap
- alert rules
- status: active, paused, disabled

### MonitorCheck

- monitor
- **`scheduled_time`** — the due-time this check belongs to; `(monitor, scheduled_time)` is **unique**, so at-least-once job redelivery (worker crash before ack → Celery re-delivers) produces exactly one check and cannot double-count uptime.
- started_at, finished_at
- status: up, degraded, down, timeout, dns_error, tls_error, redirect_error, robots_blocked, blocked_by_policy
- **failure side**: `target` (their 5xx/TLS/timeout) vs `harvest` (our resolver/egress/network) — a check runs from one worker on one network, so a failure may be Harvest's problem, not the target's; incidents open only on `target`-attributed failures (or after corroboration) to avoid false incidents from our own blips.
- status code
- final URL
- duration (with a configurable **`degraded` latency threshold** separating "slow but up" from "down")
- failure category
- response hash where applicable

Multi-vantage checking (checking from more than one location before declaring down) is the documented extension that makes uptime claims trustworthy.

### Incident lifecycle

- incident opened after configurable failure threshold
- incident acknowledged by user
- incident resolved after recovery threshold
- incident re-opened if failure returns
- incident timeline stores checks, alerts, acknowledgements, comments, and recovery

### Uptime metrics

- uptime percentage by period
- p50/p95 response time
- consecutive failures
- mean time to recovery
- alert delivery success rate

---

## 11. Web Scraper & Crawl Frontier

The scraper is a controlled URL intelligence job, not an unrestricted crawler.

### CrawlJob

- organization, workspace
- seed URL(s)
- crawl policy
- status: pending, running, paused, completed, failed, cancelled
- max depth, pages, bytes, runtime
- started_at, finished_at

### Frontier states

- pending
- in_progress
- fetched
- skipped
- failed
- retry_scheduled

### Skip reasons

- already seen
- robots disallowed
- off-domain
- denied domain
- too deep
- max pages reached
- non-HTML
- too large
- duplicate content
- SSRF blocked
- unsupported scheme

### Politeness

- robots.txt fetched and cached per host
- `Allow`, `Disallow`, `Crawl-delay` support
- longest-match rule behavior
- `Retry-After` respected
- per-domain token-bucket rate limiter
- user agent configured and visible
- crawl budget limits per organization/workspace

### Extraction

- page title
- meta description
- canonical URL
- headings
- links
- basic content hash
- optional configured extraction rules

---

## 12. RSS / Atom Feed Watcher

### FeedSubscription

- organization, workspace
- source URL asset
- feed URL
- status: active, paused, failed
- polling interval
- last_polled_at
- last_success_at
- failure count

### FeedItem

- subscription
- GUID/id
- title
- link URL asset
- author
- summary hash
- published_at
- first_seen_at
- last_seen_at

### Detection

- new item
- removed item — **distinguished from aged-out**: feeds only expose the latest N items, so an item leaving the window is normal churn, not a removal. A genuine removal is inferred only when an item disappears while newer siblings it previously coexisted with remain, or per feed policy; otherwise it is recorded as aged-out and does not alert.
- title changed
- summary changed (over canonical form, §8)
- link changed
- feed unavailable
- malformed feed
- feed redirected

---

## 13. Sitemap Watcher

### SitemapSubscription

- organization, workspace
- sitemap URL asset
- status
- polling interval
- last_polled_at
- last_success_at

### SitemapURLSnapshot

- discovered URL asset
- loc
- lastmod
- changefreq
- priority
- content hash of sitemap row if needed
- first_seen_at
- last_seen_at

### Detection

- new URL discovered
- URL removed
- `lastmod` changed
- sitemap unavailable
- malformed sitemap
- sitemap index expansion
- sitemap too large / exceeds policy

---

## 14. Background Job Architecture

Celery + Redis power all slow work.

### Job types

- `fetch_url`
- `extract_metadata`
- `trace_redirects`
- `check_health`
- `crawl_site`
- `poll_feed`
- `poll_sitemap`
- `deliver_alert`
- `send_webhook`
- `cleanup_snapshots`
- `aggregate_metrics`
- `expire_short_links`

### JobRun

- organization, workspace
- job type
- target object
- status: queued, running, retrying, succeeded, failed, cancelled, expired
- attempt count
- celery task id
- idempotency key
- started_at, finished_at
- last_heartbeat_at
- failure category
- internal detail
- user-safe message

### Job guarantees

- Enqueue jobs with `transaction.on_commit()`.
- Jobs are idempotent.
- Terminal jobs are not mutated except for retention metadata.
- Bounded retries by error category.
- Timeouts are explicit per job type.
- Dead-letter / failed-job queue is visible in support tooling.
- Per-organization concurrency limits prevent one tenant from starving others.
- Fast checks, crawl jobs, and feed/sitemap jobs can use separate queues.

### 14a. Recurring-Check Scheduler (due-time dispatcher)

Monitoring and feed/sitemap watching are recurring at per-entity intervals — this is a **due-time scheduling problem**, not a fixed set of Celery Beat entries. Beat schedules a config-defined set of periodic tasks; it does not drive thousands of per-monitor dynamic intervals each with its own next-due time.

**Architecture:**
- Every monitor/subscription carries a **`next_check_at`**. A frequent, cheap beat tick (the *dispatcher*) queries "entities where `next_check_at <= now`," **claims** them (row lock / `SKIP LOCKED` or atomic status flip), enqueues their check jobs, and advances `next_check_at` by the interval.
- **Missed-tick / catch-up policy: fire once, no stacking.** If the dispatcher was down, overdue entities each run once on recovery and advance from now — they do not fire N backlogged times.
- **Per-entity no-overlap guard.** A check running longer than its interval must not have a second check launched on top of it; the claim step sets an in-flight marker cleared on completion/timeout, so a slow target cannot accumulate concurrent checks.
- **Jitter.** Due times are jittered so a cohort of monitors created together (same interval) does not fire in the same second forever — protecting Harvest's workers and avoiding synchronized load against popular target domains.
- **Per-tenant scheduling fairness.** The dispatch query and enqueue interleave tenants; one organization with thousands of monitors must not delay another tenant's due checks. (Complements per-org job concurrency, §14.)
- The dispatcher is idempotent and safe to run on multiple beat processes (claims are atomic).

---

## 15. Alerts, Notifications & Webhooks

### AlertRule

- organization, workspace
- target type: URL asset, monitor, feed, sitemap, short link, metadata change
- condition
- severity
- suppression window
- delivery channels
- enabled/disabled

### Alert triggers

- URL down
- URL recovered
- response time degraded
- TLS error
- DNS error
- redirect chain changed
- HTTPS downgrade detected
- canonical URL changed
- metadata changed
- content hash changed
- feed item discovered
- sitemap URL discovered
- short link expired
- quota exceeded
- SSRF/security block detected

### Channels

- email
- in-app notification
- signed webhook
- Slack-compatible webhook as an extension if desired

### AlertDelivery

- alert rule
- incident/event
- channel
- status
- provider response
- attempts
- delivered_at
- failed_at

---

## 16. API Contract

Base path: `/api/v1/`.

### API principles

- DRF implementation.
- OpenAPI schema generated and checked in CI.
- Cursor pagination for lists.
- Stable error envelope.
- Organization-scoped API keys hashed at rest.
- Session auth for first-party web, API key auth for programmatic clients.
- Idempotency keys for URL submission, short-link creation, monitor creation, and job-triggering endpoints.
- Per-organization rate limits and quota checks.
- `X-Request-ID` included in responses.

### Example endpoint groups

```text
/api/v1/url-assets/
/api/v1/url-assets/{id}/
/api/v1/url-assets/{id}/metadata/
/api/v1/url-assets/{id}/content-snapshots/
/api/v1/url-assets/{id}/redirect-traces/
/api/v1/url-assets/{id}/health/
/api/v1/short-links/
/api/v1/short-links/{id}/
/api/v1/monitors/
/api/v1/monitors/{id}/checks/
/api/v1/incidents/
/api/v1/incidents/{id}/acknowledge/
/api/v1/feeds/
/api/v1/feeds/{id}/items/
/api/v1/sitemaps/
/api/v1/sitemaps/{id}/urls/
/api/v1/jobs/
/api/v1/alerts/
/api/v1/webhooks/
/api/v1/usage/
```

### Error envelope

```json
{
  "error": {
    "code": "quota_exceeded",
    "message": "This workspace has reached its daily fetch limit.",
    "request_id": "...",
    "details": {}
  }
}
```

---

## 17. Web Layer — Django + HTMX

The web app is an operational dashboard, not a marketing page.

### Core screens

- Organization/workspace dashboard
- URL asset list and detail page
- Add URL / bulk add URLs
- URL intelligence timeline
- Metadata snapshot history
- Redirect trace viewer
- Link health monitor dashboard
- Incident inbox
- Short-link manager
- Feed watcher dashboard
- Sitemap watcher dashboard
- Crawl job dashboard
- Job queue/status page
- Alert settings
- API key settings
- Usage/quota dashboard
- Support/admin console

### HTMX workflows

- Submit URL and poll enrichment status.
- Run/re-run metadata extraction.
- Run/re-run redirect trace.
- Refresh health panel.
- Acknowledge incident inline.
- Pause/resume monitor.
- Create/disable short link.
- Poll job progress.
- Update alert rule inline.
- Copy short URL with UI feedback.
- Load snapshot diffs without full page reload.
- Filter dashboards with partial swaps.

### HTMX rules

- Every HTMX mutation has a full-page fallback.
- Partial responses enforce the same permissions as full pages.
- Expired sessions return safe redirects/prompts.
- No template performs business logic or outbound fetching.
- OOB swaps update dashboard counters after mutations.

---

## 18. Usage, Quotas & Abuse Controls

### UsageLedger

Tracks:

- URLs submitted
- fetches performed
- bytes fetched
- metadata extractions
- redirect traces
- monitor checks
- crawl pages
- feed polls
- sitemap polls
- short-link clicks
- alert deliveries
- API requests
- failed jobs

### QuotaPolicy

Dimensions:

- max URL assets
- max monitors
- max check frequency
- max daily fetches
- max daily bytes fetched
- max crawl depth/pages/bytes/runtime
- max feed/sitemap subscriptions
- max API requests
- max concurrent jobs
- max short links
- max alert deliveries

### Abuse controls

- URL submission rate limits.
- API key throttles.
- Worker concurrency per organization.
- SSRF blocks.
- Domain denylist/allowlist.
- Optional malware/phishing domain screening hook.
- Support-visible quota decisions.

---

## 19. Security, Privacy & Compliance Readiness

- Tenant isolation enforced across web, API, jobs, exports, and support tools (application-layer; object storage not yet integrated).
- SSRF-safe fetcher is mandatory for all outbound requests.
- Private/internal IP ranges are blocked by default.
- Unsupported schemes are blocked.
- Redirect targets are revalidated.
- Response size and time limits are enforced.
- API keys are hashed at rest and shown only once at creation.
- Webhook signatures are HMAC-SHA256 derived from the app secret; per-channel provider credentials live in `NotificationChannel.config` in plaintext (known gap — see docs/security-review.md).
- Sensitive logs redact API keys, webhook secrets, cookies, authorization headers, and full bodies.
- Object storage keys are organization/workspace scoped.
- Signed URLs are short-lived where used.
- Customer exports are scoped and audited.
- Data deletion/retention policy is documented in docs/data-policy.md and enforced by ops.tasks.cleanup_expired_artifacts.
- Support access is audited with reason codes.
- `DEBUG=False`, real `ALLOWED_HOSTS`, HTTPS-only, secure cookies, CSRF, HSTS.
- Rate limiting on auth, API, URL submission, and job-triggering endpoints.
- Production follows Django deployment checks and an OWASP-style web application security review.

---

## 20. Data Retention & Storage Lifecycle

- Fetch snapshots retain headers and metadata according to workspace policy.
- Full HTML/content artifacts can expire earlier than metadata.
- **Comparison baseline is retained past raw-body expiry.** Change detection needs the previous state to diff against, so the cheap canonical hash/summary (§8) is kept as a durable comparison key even after the expensive raw artifact is cleaned up — a retention sweep can never delete the thing a diff depends on.
- Monitor checks are aggregated over time to control table size.
- Raw response bodies are capped and stored in PostgreSQL today; an object-storage seam exists but is not wired.
- Short-link click events can roll up into aggregates after retention period.
- Feed/sitemap history retains enough snapshots for change detection and audit.
- Organization deletion cascades all tenant data and writes an OrganizationDeletionRecord tombstone that outlives the tenant (organizations.services.delete_organization).
- Legal hold/admin retention override exists for enterprise support cases where enabled.

---

## 21. Domain Events & Transactional Outbox

### DomainEvent examples

- `URLAssetCreated`
- `URLAssetArchived`
- `FetchCompleted`
- `FetchBlockedByPolicy`
- `MetadataExtracted`
- `MetadataChanged`
- `RedirectTraceCompleted`
- `RedirectChainChanged`
- `MonitorCheckCompleted`
- `HealthStateChanged`
- `IncidentOpened`
- `IncidentAcknowledged`
- `IncidentResolved`
- `ShortLinkCreated`
- `ShortLinkClicked`
- `FeedItemDiscovered`
- `SitemapURLDiscovered`
- `AlertTriggered`
- `WebhookDelivered`
- `QuotaExceeded`

### Outbox uses

- email alerts
- webhook deliveries
- metrics aggregation
- incident notifications
- cleanup jobs
- support/security alerts

Audit log records facts. Outbox drives reliable side effects.

---

## 22. Support Console

Internal support/admin tooling is part of production scope.

Support users can inspect:

- organization and workspace status
- URL asset timeline
- fetch diagnostics
- DNS/IP resolution log
- SSRF policy decisions
- robots decisions
- redirect traces
- health checks and incident history
- job timeline and retry history
- alert delivery log
- quota decisions
- API key status metadata, never raw keys
- webhook delivery status
- object storage references
- audit timeline

Support actions:

- pause/resume monitor with reason
- retry safe failed job
- cancel stuck job
- re-run fetch/trace/extraction
- rotate compromised API key marker
- suspend organization
- export audit bundle

All support actions require permission and audit reason.

---

## 23. Observability & Metrics

Structured logs include:

- request id
- organization id
- workspace id
- actor id
- job id
- URL asset id
- hostname/domain
- event type
- latency
- failure category

Metrics:

- fetch success rate
- fetch failure rate by category
- SSRF block count
- robots block count
- bytes fetched
- queue depth by job type
- job duration by type
- retry count
- timeout count
- monitor uptime
- monitor check latency
- incident open/resolution count
- redirect hop count distribution
- metadata extraction failure rate
- feed poll success rate
- sitemap poll success rate
- alert delivery success rate
- API request rate
- quota exceeded count

Health endpoints:

- `/healthz` liveness
- `/readyz` readiness: DB + Redis connectivity
- optional worker heartbeat dashboard

---

## 24. Performance & Reliability Targets

### Latency (p95)

- Dashboard p95 server response: `< 300ms` excluding expensive asynchronous jobs.
- URL detail page p95: `< 400ms` using precomputed latest summaries.
- API list p95: `< 300ms` with cursor pagination.
- Job status endpoint p95: `< 150ms`.
- URL submission response: returns after validation/enqueue, not after fetch.
- Single URL health check timeout: configurable, default `10s`.
- Redirect trace max hops: default `10`.
- Metadata extraction max HTML response size: default `2 MB`, configurable by policy.
- Feed poll timeout: default `10s`.
- Sitemap poll timeout: default `20s`.
- Cleanup lag: expired artifacts removed within scheduled retention window.
- Worker crash recovery: job retries or lands in failed/retrying; no silent loss.
- No live request scores/crawls/fetches the full platform synchronously.

### Availability & error budget

| SLO | Target | Measurement window | Error budget |
|---|---|---|---|
| **API / web availability** | **99.9%** successful non-5xx responses on `/api/v1/` and authenticated web routes (excluding planned maintenance) | Rolling 30 days | ~43 minutes downtime / 30 days |
| **Public redirect (`/r/`)** | **99.95%** non-5xx | Rolling 30 days | ~22 minutes / 30 days |
| **Monitor check dispatch** | **99.5%** of due monitors claimed within 2× their interval | Rolling 30 days | Operational, not customer HTTP |

Burn alerts: page when 2% of the monthly error budget is consumed in 1 hour, or 5% in 6 hours. Track via `/ops/metrics/` (or your APM) — Harvest does not ship a hosted status SLA certificate; these are operator targets.

---

## 25. Testing Strategy

### Unit tests

- URL normalization.
- URL validation.
- SSRF policy decisions.
- Private IP blocking.
- Redirect revalidation.
- FetchResult parsing.
- Metadata extraction.
- Redirect trace loop detection.
- Short-code encoding/collision handling.
- Quota calculations.
- Alert rule matching.
- Domain event/outbox creation.

### Integration tests

- Django + HTMX URL submission/status flow.
- API URL asset creation with idempotency.
- API key authorization and tenant scoping.
- Health monitor check and incident lifecycle.
- Feed watcher diff detection.
- Sitemap watcher diff detection.
- Short-link redirects and 404/410 behavior.
- Celery eager and real-worker smoke path.
- Object storage artifact creation/cleanup.

### Security tests

- SSRF block for localhost/private/link-local/cloud metadata IPs.
- DNS-rebinding / TOCTOU: a host that resolves public at validation but private at connect is blocked (pinning proves the connection uses the validated IP).
- IPv4-mapped IPv6 (`::ffff:127.0.0.1`) and IPv6 loopback/link-local/unique-local are blocked.
- Multi-record resolution with one private IP is blocked.
- Redirect from safe URL to private IP is blocked and re-pinned at each hop.
- Unsupported schemes rejected.
- Short-link destination screening blocks/interstitials a flagged destination at creation and at click time.
- Cross-tenant object access denied in web/API/jobs/exports.
- API keys hashed and not visible after creation.
- Webhook signatures verified.
- Rate limits and quotas enforced (including short-link creation).
- Recurring dispatcher: overdue monitors fire once (no stacking); a slow monitor does not launch overlapping checks; redelivered check job yields one `MonitorCheck`.

### Performance tests

- URL detail query count.
- Dashboard query count.
- Health-check worker throughput under controlled fixture server.
- Feed/sitemap parsing on large but allowed fixtures.
- Redirect trace with max-hop fixture.

---

## 26. Production Scaffolding

- Python 3.x, Django latest stable.
- Django REST Framework + OpenAPI tooling.
- HTMX.
- PostgreSQL dev/prod; no SQLite for production scope.
- Celery + Redis + Celery Beat.
- Object storage: MinIO is available under the optional compose `object-storage` profile but is **not** integrated into the app (no django-storages wiring yet).
- Dockerfile and docker-compose: web, worker, beat, Postgres, Redis (+ optional MinIO profile).
- Gunicorn + WhiteNoise.
- `django-environ` for settings.
- Sentry error tracking (optional, enabled by setting SENTRY_DSN).
- Structured JSON logging.
- Managed Postgres/Redis/object storage in production.
- Separate dev/staging/prod settings.
- Migrations checked in CI.
- Backups and restore runbook.
- Deployment and rollback runbook.

---

## 27. Architecture Decision Records

Required ADRs:

1. `ADR-0001` — `URLAsset` is the central aggregate.
2. `ADR-0002` — Shared fetcher interface across scraper, monitor, extractor, and redirect analyzer.
3. `ADR-0003` — All outbound requests pass through SSRF-safe URL policy.
4. `ADR-0004` — Celery + Redis powers background URL intelligence jobs.
5. `ADR-0005` — HTMX polling instead of WebSockets.
6. `ADR-0006` — Robots and politeness defaults for crawl-like jobs.
7. `ADR-0007` — Short links reference URL assets instead of duplicating destinations.
8. `ADR-0008` — Snapshots are immutable evidence; current state is derived from latest snapshot/summary.
9. `ADR-0009` — Domain events/outbox drive notifications and webhooks.
10. `ADR-0010` — Public API uses DRF/OpenAPI with organization-scoped API keys.
11. `ADR-0011` — Quotas and fair scheduling protect reliability and cost.
12. `ADR-0012` — Raw content retention is limited; metadata and aggregates live longer.
13. `ADR-0013` — SSRF is closed by resolve-once / validate-all-IPs / connect-to-pinned-IP (IPv6-aware), re-pinned at every redirect hop; the client never re-resolves at connect time.
14. `ADR-0014` — Recurring checks use a due-time dispatcher (`next_check_at` claim-and-advance) with fire-once catch-up, per-entity no-overlap, jitter, and per-tenant fairness — not per-entity Celery Beat entries.
15. `ADR-0015` — Outbound-redirect abuse is first-class: destination screening at creation and click time, interstitial for flagged/new links, creation rate limits, and takedown; the public redirect endpoint is a separate cache-friendly, bot-filtered surface.
16. `ADR-0016` — Change detection canonicalizes before hashing; raw-byte hashing is never the change signal, and aged-out is distinguished from removed.
17. `ADR-0017` — Check/poll results carry `(entity, scheduled_time)` occurrence identity so at-least-once redelivery cannot double-count.

---

## 28. Definition of Done

1. Harvest runs as a Django + HTMX web app with DRF API, Postgres, Celery workers, Redis, and scheduled jobs.
2. Organizations, workspaces, memberships, roles, API keys, and tenant isolation are implemented and tested.
3. `URLAsset` is the central aggregate; short links, metadata, health checks, redirect traces, feed/sitemap watchers, jobs, alerts, and snapshots attach to it.
4. All outbound network requests use the shared SSRF-safe fetcher, which resolves once, validates all resolved IPs (IPv4 + IPv6), and connects to the pinned validated IP, re-pinned at each redirect hop; DNS-rebinding, IPv4-mapped-IPv6, and redirect-to-private bypasses are blocked and tested.
5. URL submission returns quickly after validation/enqueue; slow intelligence work runs in background jobs.
6. Metadata extraction stores immutable snapshots and detects meaningful changes.
7. Redirect analyzer records full redirect chains and detects loops, excessive hops, cross-domain hops, and HTTPS downgrades.
8. Link health monitors run via a due-time dispatcher (fire-once catch-up, per-monitor no-overlap, jitter, per-tenant fairness), create monitor checks with `(monitor, scheduled_time)` occurrence identity, attribute failures to our-side vs target-side, open/resolve incidents, and trigger alerts.
9. RSS/Atom watcher detects new/changed/removed feed items.
10. Sitemap watcher detects new/changed/removed sitemap URLs and handles sitemap indexes within policy limits.
11. Shortener supports generated codes, custom aliases, correct redirect semantics, 404 vs. 410, expiry, click limits, and click analytics.
12. API exposes URL assets, metadata, redirect traces, monitors, incidents, short links, feeds, sitemaps, jobs, alerts, and usage with OpenAPI docs.
13. HTMX dashboard supports URL submission, job polling, metadata refresh, redirect trace, monitor control, incident acknowledgement, short-link management, and alert settings.
14. Domain events and outbox drive notifications/webhooks reliably after commit.
15. Usage ledgers, quotas, and fair scheduling prevent abuse and noisy-neighbor behavior.
16. Support console provides job, fetch, redirect, robots, quota, alert, and audit diagnostics with audited support actions.
17. Observability is live: structured JSON logs with request correlation, health/readiness endpoints, job failure visibility, queue-health alerting, and optional Sentry error tracking.
18. Security posture is verifiable: `DEBUG=False`, env secrets, HTTPS, secure cookies, CSRF, rate limits, SSRF tests, API key hashing, tenant isolation tests.
19. Retention and cleanup jobs remove expired artifacts and roll up high-volume data.
20. CI passes lint, tests against Postgres, migration checks, dependency scan (pip-audit), OpenAPI schema generation, and a Docker build + smoke test. (Static type checking is not currently run.)
21. `docker-compose up` runs web + worker + beat + Postgres + Redis locally with seeded demo data (MinIO via `--profile object-storage`, unused by the app).
22. ADRs, runbooks, API docs, and deployment instructions are included.
23. The shortener screens destinations at creation and click time, shows an interstitial for flagged/new links, rate-limits creation, supports abuse-report/takedown, and serves the public redirect from cache with buffered, bot-filtered click analytics.
24. Change detection canonicalizes before hashing (volatile regions stripped, optional watched-region), does not fire on cosmetic churn, and distinguishes aged-out from removed feed items.
25. The comparison baseline (canonical hash/summary) is retained past raw-body expiry so diffs never lose their baseline to a retention sweep.
26. Recurring-check scheduling, SSRF pinning, occurrence identity, and outbound-redirect abuse controls each have dedicated tests.

---

## 29. Suggested Build Order

This is a build order for the full product, not an MVP. Each step should be production-shaped when completed.

1. Django + Postgres + Redis + Celery + docker-compose scaffold; env-driven settings; CI skeleton.
2. Organizations, workspaces, memberships, roles, API keys, tenant-scoped base models, and audit events.
3. `URLAsset` model, URL normalization, idempotent creation, tenant isolation tests.
4. SSRF-safe `Fetcher` interface: resolve-once / validate-all-IPs (IPv4+IPv6) / connect-to-pinned-IP, per-hop re-pin, streaming size cap, fixture-server + rebinding tests.
5. Job infrastructure: `JobRun`, Celery tasks, queues, retries, status polling, HTMX job panel.
6. Metadata extraction, immutable metadata/content snapshots, and change detection with canonicalization before hashing.
7. Redirect analyzer with `RedirectTrace` and `RedirectHop`.
8. Recurring-check due-time dispatcher (`next_check_at`, fire-once catch-up, no-overlap, jitter, fairness); health monitors, monitor checks with occurrence identity + failure attribution, incident lifecycle, alert rules.
9. Short-link module with code generation, custom aliases, redirects, analytics; outbound-redirect abuse controls (creation/click screening, interstitial, creation rate limits, takedown) and cache-served, bot-filtered redirect hot path.
10. Feed watcher: RSS/Atom polling, feed item diffs, alert triggers.
11. Sitemap watcher: sitemap and sitemap-index polling, URL diffs, alert triggers.
12. Controlled crawler: frontier, robots cache, per-domain politeness, skip reasons, extraction.
13. API layer with DRF routes, OpenAPI, cursor pagination, idempotency, stable errors, API-key throttles.
14. HTMX dashboards: URL detail, metadata history, redirect trace, monitors, incidents, short links, feed/sitemap watchers, jobs, alerts, usage.
15. Domain events, outbox, notifications, signed webhooks, alert delivery logs.
16. Quotas, usage ledger, fair scheduling, abuse controls, organization settings.
17. Support console and diagnostics.
18. Retention policies, cleanup jobs, rollups, backup/restore runbook.
19. Observability: structured logs, metrics, Sentry, health/readiness, worker heartbeat.
20. Security hardening: SSRF regression suite, tenant isolation suite, API key hashing, webhook signing, rate limits, secure deployment settings.
21. Performance/query checks and seeded realistic demo dataset.
22. Final Definition of Done walkthrough and deployment.

---

## 30. Product Non-Goals

These are intentional product boundaries, not MVP omissions:

- No browser automation or JavaScript rendering engine in the base product.
- No CAPTCHA bypassing, bot evasion, proxy rotation, or anti-blocking circumvention.
- No crawling private/authenticated sites unless explicitly added through a safe credential model later.
- No malware verdict guarantee; optional domain/malware screening is a hook, not a security certification.
- No global internet-scale crawler. Harvest monitors and analyzes customer-submitted URL assets and controlled crawls.
- No WebSockets; HTMX polling is the live-status mechanism.
- No separate frontend application.
- No multi-factor authentication in the base product; SSO (signed assertions) is the enterprise auth path.

---

**End of scope.**
