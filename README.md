# Harvest

Harvest is a Django + HTMX URL intelligence and monitoring platform. Every subsystem hangs off `URLAsset`: fetching, metadata snapshots, redirect traces, health checks, short links, feed/sitemap watching, jobs, alerts, usage, and audit/support diagnostics.

## Local Development

```bash
python -m venv .venv
.\.venv\Scripts\activate
python -m pip install -r requirements.lock   # hash-pinned; edit requirements.in + pip-compile to change
copy .env.example .env          # local dev reads .env (SQLite by default)
python manage.py migrate
python manage.py seed_plans     # billing plan catalogue
python manage.py seed_demo      # demo org, user, API key, short link
python manage.py runserver
```

Open `http://127.0.0.1:8000/` and sign in with `demo` / `demo`.

## Docker

The compose stack reads **`.env.docker`** (not `.env`):

```bash
copy .env.docker.example .env.docker
python -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(50))"   # paste into .env.docker
docker compose build
docker compose up -d web worker beat
```

Services: `web` (gunicorn), `worker` (Celery), `beat` (scheduler), `postgres`, `redis`, `minio`, and a one-shot `migrate` that applies migrations + seeds before anything else starts. Nightly backups run under the `backup` profile: `docker compose --profile backup up -d backup`.

> `minio` is declared in compose but **not yet integrated** — no code writes to object storage.

## Features

| Area | What's there |
|---|---|
| URL intelligence | Normalization, idempotent assets, metadata/content snapshots, canonical change detection with summaries |
| Safe fetching | One SSRF-safe `Fetcher`: resolve-once, validate every A/AAAA (incl. IPv4-mapped/NAT64/6to4), connect to the pinned IP, re-pin each redirect hop, streaming size cap, timeouts |
| Monitoring | HTTP / keyword / SSL-cert / TCP / DNS monitors, due-time dispatcher, incidents with thresholds + failure attribution, heartbeats (dead-man's switch), on-call + escalation + maintenance windows |
| Short links | Codes/aliases, correct 404/410 semantics, click limits, destination screening + interstitial, abuse report/takedown, A/B variants, geo/device targeting, QR, UTM builder, custom domains |
| Watchers | RSS/Atom feeds and sitemaps (incl. index expansion) with removed-vs-aged-out detection |
| Crawler | Frontier, robots (+ Crawl-delay), skip reasons, budgets |
| Alerts | Rules → channels (email, signed webhook, Slack/Discord/Teams/PagerDuty; SMS simulated), suppression, retry/dead-letter |
| Billing | Plans, subscriptions, trials, metered overage from the usage ledger, invoices, dunning — **payment gateway is simulated** (see below) |
| Accounts | Self-serve signup + email verification, invitations, RBAC, SSO (OIDC ID-token verification) + SCIM provisioning |
| Status | Public status pages + embeddable SVG badges, scheduled reports |
| Platform | DRF API + OpenAPI, quotas/usage, audit trail + export + SIEM streaming, API IP allowlist, support console |

## Simulated adapters (not production integrations)

These ship as working seams with stable contracts; swap the adapter for the real provider:

- **Payments** — `billing/gateway.py`. `SimulatedGateway` **refuses to start when `DJANGO_PRODUCTION=1`**; set `HARVEST_PAYMENT_GATEWAY` to a real adapter.
- **SSO** — `OIDC_JWT` mode performs **real OIDC ID-token verification** (RS256 against the IdP's JWKS, with `iss`/`aud`/`exp` and email-claim checks); no live third-party IdP has been exercised yet. `SHARED_SECRET` mode (HMAC) is dev-only. Unsigned logins require `HARVEST_SSO_ALLOW_UNSIGNED=1` and are **impossible in production**.
- **Geo lookup**, **SMS**, **ACME/TLS issuance for custom domains**, **AI change summaries** — deterministic stubs; see the module docstrings.

## Architecture

- Web UI: Django templates + HTMX polling (no SPA, no WebSockets).
- API: DRF under `/api/v1/`; OpenAPI at `/api/docs/` (staff-only when not `DEBUG`).
- Background work: Celery + Redis; recurring work via a due-time dispatcher with claim-and-advance, not per-entity beat entries.
- Evidence: fetch, metadata, content, redirect, health, feed, and sitemap results are immutable snapshots.

## Behaviour worth knowing

- **Custom-domain routing.** `harvest.middleware.CustomDomainMiddleware` swaps
  `request.urlconf` to the short-link redirect map when the `Host` matches a *verified*
  `CustomDomain`. A request to `go.acme.com/abc` therefore resolves that org's link and
  nothing else on the app is reachable on that host. Unverified/unknown hosts fall
  through to the normal urlconf.
- **Dunning.** `billing.services.run_billing_cycle` converts a trial to paid at period
  end and issues an invoice. A failed charge flips the subscription to `past_due`;
  `retry_past_due` re-attempts on a backoff up to `MAX_CHARGE_ATTEMPTS` (4), after which
  the invoice is marked `uncollectible`. A successful retry restores `active`. Quotas are
  not automatically revoked on `past_due` — that is a policy decision left to the operator.
- **Uptime history is rolled up, raw checks are not kept forever.** `MonitorCheck` rows are
  deleted at `HARVEST_SNAPSHOT_RETENTION_DAYS` (365d). `monitoring.tasks.rollup_uptime`
  aggregates them into `MonitorUptimeDay` first, so status pages and uptime reports keep
  their history; per-check detail beyond the window is gone by design.

## Operations

- [Runbook](docs/runbook.md) — deploy, rollback, incident response, on-call.
- [Backup & restore](docs/backup-restore.md) — procedure + drill log.
- [DR plan](docs/dr-plan.md) — RTO/RPO and recovery scenarios.
- [Data policy](docs/data-policy.md) — retention, residency, PII inventory, deletion.
- [Security review](docs/security-review.md) — threat model and known gaps.
- [Pentest scope](docs/pentest-scope.md) · [Capacity](docs/capacity.md) · [Subprocessors](docs/subprocessors.md) · [API versioning](docs/api-versioning.md) · [API features](docs/api-features.md) · [ADRs](docs/adr/)

## Verification

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
pytest
ruff check .
pip-audit
bandit -r . -x ./tests -ll
```

## Known limitations

Single region; no hot standby or PITR (nightly logical backup, RPO 24h). No MFA. No JavaScript rendering, bot evasion, or proxy rotation. No independent penetration test. Object storage is not wired up. See [docs/security-review.md](docs/security-review.md) for the full list.
