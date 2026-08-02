# Backup And Restore

Procedure for backing up and restoring the Harvest PostgreSQL database — the system of record. See `docs/dr-plan.md` for the failure scenarios this procedure supports.

> **An untested backup is treated as no backup.** A dump that has never been restored is an unverified claim, not a recovery capability. The [Restore Drill Log](#restore-drill-log) is the only evidence that this procedure works.

## What Is Backed Up

| Component | Backed up | Why |
|---|---|---|
| PostgreSQL | **Yes** — full logical dump | System of record; all customer data |
| Redis | No | Cache + broker; rebuildable (`docs/dr-plan.md`) |
| Object storage (MinIO) | No | No code reads or writes it; holds no customer data |
| Static assets | No | Rebuilt from the image (`Dockerfile` runs `collectstatic`) |

## Scripts

Two scripts drive everything:

| Script | Purpose |
|---|---|
| `ops/scripts/backup.sh` | `pg_dump` in **custom format** (`-Fc`) → timestamped file in `$BACKUP_DIR` |
| `ops/scripts/restore.sh` | `pg_restore` from a named dump into the target database |

Both are driven by environment:

| Variable | Meaning |
|---|---|
| `DATABASE_URL` | Connection string for the database to dump *or* restore into. Same variable the app uses (`harvest/settings.py` parses it via `dj_database_url`). |
| `BACKUP_DIR` | Directory the timestamped dumps are written to and read from. |

Custom format (`-Fc`) is what makes `pg_restore` usable: it is compressed, and it supports selective restore and parallel restore (`-j`) — a plain SQL dump does not.

> **`DATABASE_URL` selects the target. There is no confirmation prompt.** Restoring is destructive. Export `DATABASE_URL` deliberately and echo it before running `restore.sh`. The default in `harvest/settings.py` is *SQLite* (`db.sqlite3`) when `DATABASE_URL` is unset — an unset variable will not silently hit production, but it will produce a confusing failure. Set it explicitly.

## How Backups Run

Nightly, on a schedule. Two supported arrangements:

**Host cron** (simplest):

```
0 3 * * *  DATABASE_URL=... BACKUP_DIR=/var/backups/harvest /path/to/ops/scripts/backup.sh >> /var/log/harvest-backup.log 2>&1
```

**Compose `backup` service.** `docker-compose.yml` defines a `backup` service under the Compose profile `backup`. It mounts `ops/scripts`, writes to the `backup-data` volume, reaches Postgres on the compose network, and loops nightly (`sleep 86400` after each `backup.sh` run). Enable with `docker compose --profile backup up -d backup`. Compose has no built-in cron; the loop inside the service is the schedule. Host cron via `docker compose run --rm backup` remains a valid alternative.

Note that Celery Beat (`CELERY_BEAT_SCHEDULE` in `harvest/settings.py`) does **not** schedule backups. Backups are infrastructure, not application work; keeping them out of Celery means a broken app or a dead broker cannot silently stop them.

### Retention

**14 daily dumps.** `ops/scripts/backup.sh` prunes dumps in `$BACKUP_DIR` older than the retention window, leaving roughly two weeks of nightly restore points.

Consequences worth stating plainly:

- Anything older than 14 days is unrecoverable.
- Retention interacts with data policy: `docs/data-policy.md` documents a 30-day raw-body window and 365-day snapshot window, but a **restore rolls back the cleanup sweep too** — restoring a 10-day-old dump reinstates `body_preview` values that `ops.tasks.cleanup_expired_artifacts` had already cleared. The next hourly `cleanup-snapshots` run re-clears them.
- Deletion requests honoured within the last 14 days will be **undone by a restore**. Re-apply them after any production restore.

### Where Dumps Live

In `$BACKUP_DIR`, one timestamped file per run.

**By default this is a local path on one host — which means it does not survive the loss of that host or that region.** `docs/dr-plan.md` scenario 2 (region loss) is unrecoverable unless dumps are replicated off-host and off-region. Nothing in this repo does that replication; it must be arranged operationally (object-storage sync, a managed provider's backup service, or an offsite copy job). This is a known gap.

## Restoring

**Always restore into staging first.** Never point `restore.sh` at production as the first attempt.

### 1. Restore into staging

```
export DATABASE_URL=postgres://harvest:harvest@staging-db:5432/harvest
export BACKUP_DIR=/var/backups/harvest
ops/scripts/restore.sh <dump-file>
```

### 2. Bring the schema forward

```
python manage.py migrate
```

The dump reflects the schema at backup time. If the current image is ahead, migrations must run before the app will boot. If the current image is *behind* the dump, roll the image forward rather than restoring into an older schema.

### 3. Verification

Do not declare a restore successful until all of these pass.

| # | Check | Command / method | Pass condition |
|---|---|---|---|
| 1 | Django system check | `python manage.py check` | Exits 0, no errors |
| 2 | Migration state | `python manage.py showmigrations` | No unapplied migrations |
| 3 | Row-count spot checks | See below | Counts within expectation for the dump's timestamp |
| 4 | Tenant-scoped data access | See below | Each org sees only its own rows |
| 5 | App boots | Start `web`; hit `/ops/healthz/` and `/ops/readyz/` | Both healthy |

**Row-count spot checks** — compare against the source (or against expectations for the dump's age):

```python
python manage.py shell -c "
from organizations.models import Organization, Membership
from urls.models import URLAsset
from monitoring.models import HealthMonitor, MonitorCheck
from shortlinks.models import ShortLink, ClickEvent
from audit.models import AuditEvent
for m in (Organization, Membership, URLAsset, HealthMonitor, MonitorCheck, ShortLink, ClickEvent, AuditEvent):
    print(m.__name__, m.objects.count())
"
```

A zero count on a table you expect to be populated means a partial restore — investigate before proceeding.

**Tenant-scoped data access check** — the restore must not have flattened tenant isolation. Confirm that per-organization scoping still holds:

```python
python manage.py shell -c "
from organizations.models import Organization
from urls.models import URLAsset
for org in Organization.objects.all()[:5]:
    scoped = URLAsset.objects.filter(organization=org).count()
    print(org.slug, 'assets:', scoped)
assert URLAsset.objects.filter(organization__isnull=True).count() == 0, 'orphaned assets'
"
```

Then exercise it through the API, which is where isolation is actually enforced (`api/permissions.py: OrganizationScopedPermission`, `api/views.py: OrganizationScopedViewSet`): authenticate with one org's API key and confirm `/api/v1/url-assets/` returns only that org's rows. Cross-tenant isolation has automated coverage in `tests/test_security.py`, but **those tests run against a test database, not against your restored data** — the point of this check is to confirm the restored rows carry correct `organization_id` values.

### 4. Promote to production

Only after staging verification passes:

1. Stop `beat`, then `worker`, then `web` (beat first — no new scheduled work against a database being replaced).
2. Run `restore.sh` against the production `DATABASE_URL`.
3. Run `python manage.py migrate`.
4. Repeat verification checks 1–5 against production.
5. Start `web`, confirm `/ops/readyz/`, then `worker`, then `beat`.
6. Re-apply any deletion requests processed since the dump was taken (see [Retention](#retention)).

## Restore Drill

A drill is a full restore of a real production dump into staging, timed, with the verification table above completed. Target cadence: **quarterly**, and after any change to `backup.sh`, `restore.sh`, or the database version.

A drill answers three questions the backup itself cannot:

1. Does the dump actually restore, or is it silently truncated/corrupt?
2. How long does it take — i.e. is the 4-hour RTO in `docs/dr-plan.md` real?
3. How much data is lost — i.e. is the 24-hour RPO real?

### Restore Drill Log

The procedure below has been executed end-to-end against a real dump. It is a
**verified** capability, with the caveats in the Notes column.

| Date | Operator | Dump restored | Result | Duration | Notes |
|---|---|---|---|---|---|
| 2026-07-16 | Engineering (initial drill) | `harvest-20260716T141342Z.dump` (286,542 bytes, `pg_dump` custom format, Postgres 17) | **PASS** | ~3 s restore; ~30 s end-to-end incl. target creation | Restored into a fresh `harvest_staging` database on the compose stack. `pg_restore --list` verification passed; post-restore row counts returned organizations=1, url_assets=1, monitors=1, short_links=1, audit_events=0 — matching source. Drill used a seeded demo dataset, **not** a production-scale dump: the ~3 s figure validates the *procedure*, not the RTO at production volume. Re-run against a representative dataset before relying on the 4 h RTO. |

Fill one row per drill. "Result" should be pass/fail against the verification table, not a general impression. "Duration" is wall-clock from starting `restore.sh` to verification check 5 passing — that number is what validates or refutes the RTO target.
