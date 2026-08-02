# Disaster Recovery Plan

Status: internal working document. A database restore drill was completed 2026-07-16 (see [Last Tested](#last-tested) and `docs/backup-restore.md`). Region-loss and bad-deploy scenarios have not been live-drilled.

## Scope

| Component | Role | Recoverable from |
|---|---|---|
| PostgreSQL | **System of record.** All tenant data: organizations, URL assets, snapshots, monitors, checks, incidents, short links, click events, audit/outbox events, billing rows. | Logical backup (`docs/backup-restore.md`) |
| Redis | Cache + Celery broker/result backend (`CACHE_URL`, `CELERY_BROKER_URL`). Holds short-link resolution payloads, DRF throttle counters, idempotency records, queued job payloads. | **Rebuildable.** Not backed up. |
| Object storage | **Currently unused.** `docker-compose.yml` declares a `minio` service and a `minio-data` volume, but no application code reads or writes it — there is no `STORAGES["default"]` entry in `harvest/settings.py` (only `staticfiles`, served by WhiteNoise from the image). No customer artifact lives in object storage. | N/A |
| Static assets | Baked into the container image at build time (`Dockerfile` runs `collectstatic`). | Rebuild image |

Because Postgres is the only stateful component holding customer data, this plan is effectively a Postgres recovery plan.

### Redis is rebuildable, not backed up

Losing Redis costs in-flight work, not durable data:

- Short-link cache entries are re-derived from `ShortLink` rows on the next miss (`shortlinks/services.py: resolve_short_link`).
- Throttle counters reset (fail-open toward the customer for one window).
- Idempotency records reset — a client replaying a key within the window may get a duplicate side effect.
- **Queued Celery tasks are lost.** Recurring work self-heals: `CELERY_BEAT_SCHEDULE` re-dispatches due monitors (30s), feeds/sitemaps (60s), the outbox (15s), and reaper tasks re-claim rows stuck `in_progress`. One-shot tasks queued at the moment of loss do not self-heal.

## Objectives

| Metric | Target | Basis |
|---|---|---|
| **RTO** | **4 hours** | Time to provision a replacement Postgres, restore the most recent dump, and cut traffic over. |
| **RPO** | **24 hours** | The documented backup is a **nightly logical dump** (`pg_dump` custom format). Worst case, a failure just before the next run loses a full day of writes. |

These are the objectives for the backup mechanism that is actually documented. The 2026-07-16 restore drill timed procedure validation on a seeded demo dataset (~3 s restore / ~30 s end-to-end); it does **not** prove the 4 h RTO at production volume — re-run against a representative dump before treating RTO as measured.

> **Continuous WAL archiving is NOT configured.** Point-in-time recovery via `archive_command`/`archive_mode` (or a managed provider's PITR feature) would reduce RPO from 24 hours to minutes. It is not set up in `docker-compose.yml` and there is no archiving configuration in the repo. Until it is, RPO 24h stands.

## Dependency

This plan **depends entirely on `docs/backup-restore.md`**. Every scenario below assumes a restorable dump produced by `ops/scripts/backup.sh` and restored with `ops/scripts/restore.sh`. If those backups are not running, or have never been test-restored, the RTO/RPO figures above are aspirational only. An untested backup is treated as no backup.

## Failure Scenarios

### 1. Database loss (corruption, accidental drop, volume failure)

Impact: total outage. Every request path touches Postgres.

1. Stop `beat` first, then `worker`, then `web` — beat first so no new scheduled work is emitted against a broken/partial database.
2. Provision a fresh Postgres instance (compose: recreate `postgres` with a new `postgres-data` volume; production: new managed instance).
3. Identify the newest dump in `BACKUP_DIR`.
4. **Restore into staging first** and run the verification steps in `docs/backup-restore.md` (`python manage.py check`, row-count spot checks, tenant-scoped data access check).
5. Point `DATABASE_URL` at the restored instance and run `python manage.py migrate` — the dump may predate the current image's migrations.
6. Start `web`, verify `/ops/healthz/` and `/ops/readyz/`, then start `worker` and `beat`.
7. Expect a burst of catch-up work. Monitor dispatch is fire-once (`monitoring/services.py: claim_due_monitors` advances `next_check_at` from *now*), so no backlog stacks.
8. Data written after the dump is lost. Communicate the window (up to 24h).

### 2. Region loss

**Not covered by any automated mechanism.** Harvest is single-region with no hot standby (see [Not Covered](#not-covered)). Recovery is a manual rebuild:

1. Provision Postgres, Redis, and app compute in a surviving region.
2. Restore the latest dump per `docs/backup-restore.md`. This requires the dump to exist outside the failed region — **verify your `BACKUP_DIR` is replicated off-region; if dumps live only on the failed region's volume, there is no recovery.**
3. Rebuild the app image (nothing region-specific is baked in) and set `DATABASE_URL`, `CACHE_URL`, `CELERY_BROKER_URL`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `HARVEST_PUBLIC_BASE_URL`, and `SECRET_KEY` for the new region.
4. Repoint DNS: the apex/app host, plus any customer custom domains routed by `harvest.middleware.CustomDomainMiddleware`.
5. RTO in this scenario **exceeds the 4-hour target** — it includes manual provisioning and DNS propagation. Treat 4h as the DB-loss figure only.

`Organization.data_residency` does **not** constrain where you may fail over to; it is an advisory field with no enforcement (see `docs/data-policy.md`).

### 3. Broker/cache loss (Redis)

Impact: partial degradation, not data loss.

1. Restart or replace Redis. No restore step — there is no Redis backup and none is needed.
2. Workers reconnect; `beat` re-emits recurring schedules within one interval (worst case 3600s for the hourly sweeps: `cleanup-snapshots`, `run-billing-cycle`, `retry-past-due`, `dispatch-due-reports`).
3. Reaper tasks (`reap-stuck-monitors`, `reap-stuck-feeds`, `reap-stuck-sitemaps`) release rows left `in_progress` by workers that died mid-task.
4. Undelivered alerts recover on their own: `AlertDelivery` rows persist in Postgres with `status`/`next_attempt_at`, and `retry-failed-alerts` re-attempts them every 60s.
5. Unprocessed `OutboxEvent` rows persist in Postgres and are picked up by `process-outbox` (every 15s).
6. Cache misses repopulate on read. Expect a brief latency bump on `/r/<code>/` while the short-link cache refills.

**If Redis is replaced with an empty instance, do not also assume the cache is warm.** With a *shared* cache this is self-correcting; see `docs/adr/ADR-0018-cache-invalidation.md` for why a per-process `LocMemCache` is not acceptable in production.

### 4. Bad deploy

Impact: varies. This is the most likely scenario and the cheapest to recover.

Follow `docs/runbook.md` → Rollback:

1. Stop `beat` first so no new scheduled work is emitted.
2. Roll `web` and `worker` to the previous image.
3. **Check whether the migrations in the bad release are backward-compatible before reverting database changes.** A forward-only migration that dropped or rewrote a column cannot be undone by rolling the image back — that converts a bad deploy into scenario 1 (restore from dump, losing writes since the dump).
4. Confirm `/ops/readyz/` and inspect failed `JobRun` records (`jobs.models.JobRun`, indexed on `(organization, status)` and `(status, job_type)`).
5. Restart `beat` last.

If the bad deploy corrupted data rather than code, escalate to scenario 1.

## Last Tested

| Date | Scenario | Operator | Result | RTO achieved | RPO achieved | Notes |
|---|---|---|---|---|---|---|
| 2026-07-16 | Database loss (restore drill) | Engineering | **PASS** (procedure) | ~30 s e2e on demo dataset | Dump age at restore (nightly logical) | Restored `harvest-20260716T141342Z.dump` into fresh `harvest_staging` on compose. Row counts matched source. Validates procedure, not production-scale RTO. Full log: `docs/backup-restore.md` → Restore Drill Log. |
| _(not yet run)_ | Region loss | — | — | — | — | Manual rebuild; requires off-region dump copies. |
| _(not yet run)_ | Bad deploy rollback | — | — | — | — | Covered by runbook; not live-timed. |

## Not Covered

Stated plainly, these are known absences, not oversights pending documentation:

- **Single region only.** No multi-region deployment, no automated regional failover.
- **No hot standby / read replica.** No streaming replication is configured. Recovery is restore-from-dump, not promote-a-replica.
- **No point-in-time recovery.** WAL archiving is not configured (see [Objectives](#objectives)).
- **No automated failover.** Every scenario above is a manual runbook executed by a human.
- **Backup restore drilled on demo scale only.** Procedure PASS 2026-07-16; production-volume RTO not yet measured.
- **Redis is not backed up.** By design — but in-flight one-shot tasks are genuinely lost on broker failure.
- **No off-region backup replication is configured in-repo.** `BACKUP_DIR` is a local path by default. Region loss is unrecoverable unless this is arranged operationally.
- **Object storage DR is out of scope** because no code uses object storage. If artifacts are ever moved to MinIO/S3, this plan must be revised — the MinIO volume in compose is not backed up.
