# Data Policy

Retention, residency, deletion, and PII inventory for Harvest. Every statement below is grounded in code; where a control is advisory, simulated, or absent, this document says so rather than implying coverage.

**No compliance certification is claimed.** Harvest is not SOC 2, ISO 27001, or HIPAA certified, has not been audited by a third party, and ships no DPA template. This document describes what the code does — nothing more.

## Retention

Two windows, both configurable, both in `harvest/settings.py`:

| Setting | Default | Applies to |
|---|---|---|
| `HARVEST_RAW_BODY_RETENTION_DAYS` | **30 days** | Raw fetched response bodies (`FetchSnapshot.body_preview`) |
| `HARVEST_SNAPSHOT_RETENTION_DAYS` | **365 days** | Snapshot/metadata records |

### How the raw-body window is enforced

`ops/tasks.py: cleanup_expired_artifacts`, scheduled hourly by `CELERY_BEAT_SCHEDULE` (`cleanup-snapshots`, every 3600s):

```python
raw_cutoff = timezone.now() - timezone.timedelta(days=settings.HARVEST_RAW_BODY_RETENTION_DAYS)
FetchSnapshot.objects.filter(created_at__lt=raw_cutoff).exclude(body_preview="").update(body_preview="")
```

The sweep **clears `FetchSnapshot.body_preview`** past the raw-body window. It does **not** delete the `FetchSnapshot` row, and it deliberately **retains the canonical hash comparison baseline** — the durable hash/summary on `MetadataSnapshot`/`ContentSnapshot` is never touched by this sweep. That is the point of the design (see `docs/adr/ADR-0012-retention.md`): heavy raw content expires early, while the cheap comparison key survives so change detection does not lose its baseline.

Consequences, stated plainly:

- After 30 days, Harvest still knows *that* a page's content hash was X on a given date; it no longer holds the body text that hashed to X.
- `body_hash` is a hash of fetched third-party page content, not of personal data Harvest collected — but if a customer monitors a URL whose body contains personal data, the hash and the 30-day body window are both derived from it.

### Snapshot and event retention (enforced)

`ops.tasks.cleanup_expired_artifacts` enforces the windows in `harvest/settings.py`:

| Setting | Default | What is deleted |
|---|---|---|
| `HARVEST_RAW_BODY_RETENTION_DAYS` | 30 | Clears `FetchSnapshot.body_preview` (row retained) |
| `HARVEST_SNAPSHOT_RETENTION_DAYS` | 365 | Snapshot rows past the window |
| `HARVEST_EVENT_RETENTION_DAYS` | 365 | `ClickEvent`, `AbuseReport`, `MonitorCheck`, `JobRun`, `AlertDelivery`, `HeartbeatEvent`, domain/outbox events |
| `HARVEST_AUDIT_RETENTION_DAYS` | ~7y | `AuditEvent` rows past the window |

`ops/tasks.py: aggregate_metrics` remains a lightweight placeholder for future rollups; it does not replace the retention sweep above.

## Residency

`Organization.data_residency` exists in `organizations/models.py`:

```python
data_residency = models.CharField(max_length=8, default="us")
```

> **This field is advisory only. No residency enforcement or regional routing is implemented.**
>
> Nothing reads the field to route requests, select a database, pin storage, or constrain where work executes. Harvest runs as a **single-region deployment** (`docs/dr-plan.md`) with one `DATABASE_URL`; every organization's data lives in the same Postgres instance regardless of the value of `data_residency`. Setting `data_residency = "eu"` changes a string in a row and nothing else.

The field is a schema seam for a future implementation. It must not be presented to customers as a residency guarantee, and it does not constrain DR failover targets.

## PII Inventory

Classification: **PII** = directly identifies a person. **Pseudonymous** = derived from personal data, not directly identifying, still in scope under GDPR. **Secret** = credential material. **Not PII** = neither.

| Model / table | Column | Classification | Retention | Notes |
|---|---|---|---|---|
| `auth.User` (Django built-in) | `username`, `email` | **PII** | Until org/user deletion | Django's default user model. Passwords are hashed by Django (PBKDF2 by default) and validated against `AUTH_PASSWORD_VALIDATORS`. |
| `auth.User` | `first_name`, `last_name` | **PII** | Until org/user deletion | Optional; populated by SCIM/SSO JIT provisioning if the caller supplies them. |
| `accounts.Invitation` | `email` | **PII** | Row persists past `expires_at` (14-day TTL); **not auto-deleted** | Email of a person who may never have been a user. `unique_together (organization, email)`. |
| `accounts.Invitation` | `token` | **Secret** | Same | SHA-256 hash of a one-time bearer token (plaintext returned once at create). Accept binds to invitee email. Scoped and time-boxed (`is_valid`). |
| `accounts.EmailVerification` | `token` | **Secret** | 48-hour TTL; row **not auto-deleted** after use | `secrets.token_urlsafe(24)`, stored raw. Single-use in effect (`is_valid` requires `verified_at is None`). |
| `accounts.SSOConnection` | `signing_secret` | **Secret** | Until org deletion | HMAC secret for assertion verification (`accounts/sso.py`). **Stored in plaintext.** Model comment states it is never returned by the API. |
| `accounts.SSOConnection` | `config` (JSONField) | **Secret** | Until org deletion | Intended for issuer/client_id/cert. Plaintext JSONField. |
| `accounts.ScimToken` | `token_hash` | Not PII | Until org deletion | SHA-256 of the raw token; **raw never stored** (`ScimToken.hash_token`). |
| `organizations.OrganizationAPIKey` | `key_hash` | Not PII | Until org deletion or revoke | **SHA-256 hash; the raw key is never stored.** `issue()` returns the raw key once; default `expires_at` is 365 days; `revoke()` / `rotate()` supported. Covered by `tests/test_security.py: test_api_keys_hashed_at_rest` and `tests/test_framework_audit_remediation.py`. |
| `organizations.OrganizationAPIKey` | `prefix` | Not PII | Until org deletion or revoke | First 12 chars of the key, for display/lookup. Not sufficient to authenticate. |
| `shortlinks.ClickEvent` | `ip_hash` | **Pseudonymous** | `HARVEST_EVENT_RETENTION_DAYS` (enforced) | `hashlib.sha256(ip.encode()).hexdigest()` (`shortlinks/services.py: record_click`). The raw IP is never persisted. **Unsalted SHA-256 over the IPv4 space is brute-forceable** — treat as pseudonymous personal data. |
| `shortlinks.ClickEvent` | `user_agent` | **Pseudonymous** | Event retention window | Full UA string, stored verbatim. Contributes to fingerprinting. Also used to classify bots (`is_bot_user_agent`). |
| `shortlinks.ClickEvent` | `referrer` | **Pseudonymous** | Event retention window | Stored verbatim. May embed identifiers or personal data placed in the referring URL by a third party. |
| `shortlinks.AbuseReport` | `reporter_email` | **PII** | `HARVEST_EVENT_RETENTION_DAYS` (enforced) | Optional; supplied by a member of the public via the report form. Swept by `ops.tasks.cleanup_expired_artifacts`. |
| `audit.AuditEvent` | `actor` (FK → `auth.User`) | **PII** (by reference) | `HARVEST_AUDIT_RETENTION_DAYS` (enforced by `ops.tasks.cleanup_expired_artifacts`) | `on_delete=SET_NULL` — deleting a user nulls the actor but **retains the event row** until the audit retention sweep. |
| `audit.AuditEvent` | `payload` (JSONField) | **Depends on emitter** | Same audit retention window | Free-form JSON. **Emitters must not place credentials or unnecessary personal data here.** |
| `audit.DomainEvent`, `audit.OutboxEvent` | `payload` (JSONField) | **Depends on emitter** | Processed/consumed operationally; not a long-term PII store | Same caveat on payload contents. |
| `audit.SiemStream` | `endpoint_url` | **Secret-bearing** | Until org deletion | Customer-supplied URL; may embed a token in the path/query. Plaintext. |
| `billing.PaymentMethod` | `brand`, `last4` | **Pseudonymous** | Until org deletion | e.g. `visa` / `4242`. |
| `billing.PaymentMethod` | `token` | **Simulated** | Until org deletion | **No PAN is stored.** `billing/gateway.py` is a `SimulatedGateway`: no real processor is integrated, and `token` holds a `secrets.token_hex` value, not a real gateway token. A real integration would store the provider's token here. Card data never enters Harvest today because no card is ever taken. |
| `alerts.NotificationChannel` | `config` (JSONField) | **Secret** | Until org deletion | **Known gap — see below.** |
| `alerts.AlertDelivery` | `payload` (JSONField) | **Depends on event** | `HARVEST_EVENT_RETENTION_DAYS` (enforced) | The alert body as delivered. Swept by `ops.tasks.cleanup_expired_artifacts`. |
| `alerts.AlertRule` | `destination` | **PII or secret** | Until org deletion | Either an email address (PII) or a webhook URL (may embed a token). Plaintext. |
| `organizations.Organization` | `api_allowed_cidrs` (JSONField) | Not PII | Until org deletion | Customer network allowlist, enforced in `api/authentication.py: _ip_allowed`. |

### Known gap: notification channel secrets are stored in plaintext

`alerts.NotificationChannel.config` is a plain `JSONField` holding `{url|email|routing_key|phone}` — Slack/Discord/Teams incoming-webhook URLs, PagerDuty routing keys, and destination addresses. **These are credentials stored in plaintext in the database.** A Slack incoming-webhook URL is a bearer credential: anyone holding it can post to the customer's channel.

There is no field-level encryption, no KMS envelope, and no vault integration anywhere in the codebase. Anyone with database read access — including anyone holding a database backup (`docs/backup-restore.md`) — can read every customer's webhook credentials. The same applies to `SSOConnection.signing_secret`, `AlertRule.destination`, and `SiemStream.endpoint_url`.

This is flagged as an accepted risk in `docs/security-review.md` → Known gaps. It is a real gap, not a theoretical one.

## Deletion

### Organization / tenant deletion

`organizations.services.delete_organization` deletes an organization, cascading tenant data and writing an audit record of the deletion.

Mechanics:

- Every tenant-owned model declares `organization = ForeignKey(Organization, on_delete=models.CASCADE)`, so the database cascade removes `Workspace`, `Membership`, `OrganizationAPIKey`, `QuotaPolicy`, `UsageLedger`, `DomainPolicy`, `URLAsset`, monitors and checks, `ShortLink` and `ClickEvent`, `AlertRule`/`AlertDelivery`/`NotificationChannel`, `AuditEvent`/`DomainEvent`/`OutboxEvent`, billing rows, `Invitation`, `SSOConnection`, `ScimToken`, and the rest of the tenant graph.
- An audit record of the deletion is written. **Note the tension:** an `AuditEvent` scoped to the deleted organization is itself cascaded away. The deletion record must therefore be retained outside the deleted org's `AuditEvent` rows (or accepted as unrecoverable) — verify this behaviour before relying on it for evidence of deletion.
- `auth.User` rows are **not** cascaded — a `User` is not organization-owned (`Membership` is the join). Deleting an organization removes memberships, not the user account. A user belonging to no other organization is left orphaned; `organizations/services.py: organization_for_user` will then raise `PermissionDenied` for them.

Caveats that must be stated:

- **Backups are not purged.** A deleted organization remains in every dump in `BACKUP_DIR` for up to the 14-day retention window (`docs/backup-restore.md`), and a restore reinstates it. Deletion is not immediate erasure from all media.
- **Redis is not purged.** Cached short-link payloads (`shortlink:<code>`, TTL 3600) survive until expiry unless invalidated. See `docs/adr/ADR-0018-cache-invalidation.md`.
- No hard-delete verification job exists to confirm the cascade left no orphans.

### Data export

**Full tenant export:** `GET /api/v1/organizations/export/` (`organizations.api.OrganizationViewSet.export`, owner session only) returns a JSON bundle via `organizations.services.export_organization`: organization metadata, workspaces, members, URL assets, monitors, incidents, short links, feeds/sitemaps, alert rules/deliveries, usage ledger, and audit events. Secrets (API key hashes, SSO/SCIM secrets, channel configs) are excluded.

**Audit-only export:** `GET /api/v1/audit-events/export/` (`audit/api.py: AuditEventViewSet.export`) returns `{"organization": <id>, "count": n, "events": [...]}`.

Scope the audit-only endpoint honestly:

- It exports **`AuditEvent` rows only** — not the full tenant graph (use the organizations export for that).
- It is **capped at 10,000 events** (`[:10000]`, ordered by `created_at` ascending). An organization with more than 10k audit events gets a **silently truncated** export with no pagination and no indication that rows were dropped.
- It is organization-scoped via `OrganizationScopedViewSet`/`request_organization`.

Beyond these endpoints, per-resource data is retrievable through the normal `/api/v1/` collections (cursor-paginated, org-scoped).

## GDPR-Style Rights

Described as mechanisms Harvest provides, not as a compliance claim. **No DPA template exists in-repo, no certification is claimed, and no third party has assessed any of this.** See `docs/subprocessors.md`.

| Right | Mechanism | Honest limitation |
|---|---|---|
| **Access / portability** | `GET /api/v1/organizations/export/` (owner) for a unified tenant bundle; `/api/v1/audit-events/export/` for audit trail; per-resource `/api/v1/` collections | Audit-only export truncates at 10k events without warning. Unified export excludes secrets by design. |
| **Erasure** | `organizations.services.delete_organization` cascades the tenant graph | Not honoured in backups for up to 14 days; a restore resurrects deleted data (re-apply deletions after any restore). No per-*user* erasure path exists — only per-organization. `AuditEvent.actor` uses `SET_NULL`, so audit rows survive user deletion by design. |
| **Rectification** | Standard `PATCH` on `/api/v1/` resources; SCIM (`/api/v1/scim/v2/Users/`) for directory-driven updates | Historical rows (snapshots, click events, audit events) are immutable by design and are not rectified. |
| **Restriction** | `Organization.is_suspended` blocks API-key auth and org lookup (`api/authentication.py`, `organizations/services.py`) | Suspension stops access; it does not stop scheduled background work from continuing to write rows. |
| **Objection to automated processing** | N/A | Harvest performs no automated decision-making about individuals. |

### Sub-processor disclosure

See `docs/subprocessors.md` for the vendor register, including the distinction between Harvest's own dependencies and customer-configured outbound egress (Slack/Discord/Teams/PagerDuty webhooks), which the customer directs.


## Uptime history vs raw check retention

`MonitorCheck` rows expire at `HARVEST_SNAPSHOT_RETENTION_DAYS` (default 365). This is a
**user-visible** consequence: the per-check detail behind a status page or uptime report
disappears at that boundary.

To avoid silently destroying the history customers actually look at,
`monitoring.services.rollup_uptime` aggregates checks into `MonitorUptimeDay`
(total/up/degraded/down, uptime %, avg+max duration) before the sweep runs:

- `rollup-uptime` is scheduled every 15 minutes, **ahead of** `cleanup-snapshots`.
- `ops.tasks.cleanup_expired_artifacts` additionally rolls up immediately before deleting,
  so a beat-ordering change cannot lose history.
- `MonitorUptimeDay` has **no expiry** — it is small and is the long-term record.

Retained after the raw window closes: daily uptime %, check counts by result, latency
avg/max. Lost: individual check timestamps, status codes, and failure categories.
