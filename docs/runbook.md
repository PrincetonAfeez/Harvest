# Harvest Runbook

Operational procedures for running Harvest. Companion documents:
[backup-restore.md](backup-restore.md) · [dr-plan.md](dr-plan.md) · [data-policy.md](data-policy.md) · [security-review.md](security-review.md)

## Deploy

1. Build a **versioned** image (never deploy `:latest` — rollback needs a previous tag):
   ```bash
   VERSION=$(git rev-parse --short HEAD)
   docker build --build-arg APP_VERSION=$VERSION -t harvest-app:$VERSION .
   ```
2. Apply migrations before shifting traffic: `python manage.py migrate --noinput`.
   Migrations must be **expand/contract** (see "Schema changes" below) so the previous
   image keeps working against the new schema.
3. Start/roll `web`, `worker`, and `beat` with the same `APP_VERSION` and environment.
4. Verify `/ops/readyz/` reports `ready` and echoes the expected `version`; check worker logs.

## Rollback

1. Stop `beat` first so no new scheduled work is emitted.
2. Roll `web` and `worker` back to the previous image tag:
   `APP_VERSION=<previous-sha> docker compose up -d web worker beat`
3. **Do not** reverse migrations by default. Expand/contract means the previous image
   is compatible with the new schema. If a contract step already ran, restore from
   backup instead (see [backup-restore.md](backup-restore.md)).
4. Confirm `/ops/readyz/` and inspect failed `JobRun` records.

## Schema changes (expand/contract)

Migrations are applied **before** the new code and must be backward compatible with
the currently-running image:

- **Expand** — add columns/tables nullable-or-defaulted; add indexes concurrently. Ship.
- **Migrate data** — backfill in a job, not in the migration, for large tables.
- **Contract** — drop the old column/table only in a *later* release, once no running
  image references it.

Never combine expand and contract in one release: that is what makes a rollback
impossible.

## Worker drain

Workers must finish in-flight fetches before exiting or a deploy kills live crawls:

- `stop_grace_period: 60s` and `stop_signal: SIGTERM` in compose trigger Celery's warm
  shutdown; the worker stops accepting new tasks and finishes what it holds.
- Monitors self-heal regardless: `monitoring.tasks.reap_stuck_monitors` clears in-flight
  markers left by a killed worker; feeds/sitemaps have equivalent reapers.
- If a deploy must not wait, drain first: `celery -A harvest control shutdown` and wait
  for the queue to quiesce.

## Celery Beat (single instance)

**Run exactly one `beat` process per environment.** Celery Beat is not leader-elected
in the default setup: two beat containers will double-dispatch every entry in
`CELERY_BEAT_SCHEDULE` (monitor claim, billing cycle, outbox, cleanup, etc.).

Operational rules:

- Compose declares a single `beat` service — do not scale it (`replicas: 1` only).
- On deploy/rollback, stop beat first and start it last (see Rollback above).
- If you need HA scheduling, introduce a RedBeat / Django-Celery-Beat lock — that is
  not configured in this repo; until then, treat multi-beat as a SEV2 misconfiguration.

## Incident response

**Severity**

| Sev | Definition | Response |
|---|---|---|
| SEV1 | Customer data exposure/loss, or the API/redirect surface is down | Page immediately, all hands, status page updated within 15 min |
| SEV2 | Core workflow broken (enrichment, monitoring, or billing) for many tenants | Page during business hours, status page updated within 60 min |
| SEV3 | Degraded/partial (one subsystem, one tenant, queue backlog) | Ticket, next business day |

**Procedure**

1. **Declare** — announce in the incident channel with a sev level and an incident lead.
2. **Communicate** — the lead owns the public status page (`/status/<slug>/`) and updates
   it on the cadence above. Do not let engineers self-report status ad hoc.
3. **Mitigate before diagnosing** — roll back (above), or flip a feature flag
   (`FLAG_CRAWLER`, `FLAG_BILLING`, `FLAG_SSO`, `FLAG_AI_SUMMARIES`) to shed a
   misbehaving subsystem without a deploy.
4. **Verify** — `/ops/readyz/`, worker logs, `ops.tasks.monitor_queue_health`, Sentry
   (if `SENTRY_DSN` is set), failed `JobRun`/`AlertDelivery` records in the support console.
5. **Resolve + review** — write a blameless postmortem within 5 business days; every
   SEV1/SEV2 must produce at least one tracked action.

**Who gets paged.** Escalation is defined per-organization in the on-call app
(`/api/v1/oncall-schedules/`, `/api/v1/escalation-policies/`) — *that is the product
feature for customers*. Harvest's **own** rotation lives with the operating team:
primary on-call carries the pager 24/7 for SEV1, secondary escalates after 15 minutes
of no ack, engineering lead after 30. Record the current rotation with your paging
provider; this repo does not store it.

## Monitoring Harvest itself

Harvest monitors customer URLs; something external must monitor Harvest:

- Point an external uptime check at `/ops/healthz/` (liveness) and `/ops/readyz/`
  (DB + cache). `readyz` returns 503 when a dependency is down — alert on that.
- `ops.tasks.monitor_queue_health` runs every 5 min and emits `QueueHealthDegraded`
  when failed jobs, dead-lettered alert deliveries, or outbox backlog cross thresholds.
- Set `SENTRY_DSN` to capture unhandled exceptions.
- Slow queries: set Postgres `log_min_duration_statement` (preferred), or
  `DB_LOG_LEVEL=DEBUG` for short-lived app-side query logging.

## Backup and restore

Automated nightly logical backups run under the compose `backup` profile
(`ops/scripts/backup.sh`, 14-day retention). **RTO 4h / RPO 24h.**
Full procedure, verification steps, and the drill log: [backup-restore.md](backup-restore.md).
Restore into staging first — never straight to production.
