# Subprocessor Register

Vendors and services that process data on Harvest's behalf, plus the customer-directed outbound integrations Harvest can send to.

> **No compliance certification is claimed and no DPA template exists in this repository.**
>
> Harvest has no SOC 2, ISO 27001, HIPAA, or equivalent certification. No Data Processing Agreement template, no Standard Contractual Clauses, and no sub-processor notification process exist in-repo. This register is a factual inventory derived from `docker-compose.yml` and application code — it is not a legal instrument, and it is not evidence of a compliance programme. Region entries below are **deployment-dependent**: nothing in this repo pins any component to a geography (see `docs/data-policy.md` → Residency).

## Register

| Vendor / service | Purpose | Data categories | Region | Status |
|---|---|---|---|---|
| **PostgreSQL** | System of record. All application reads and writes. | **All customer data** — organizations, users, memberships, URL assets, fetch/metadata/content snapshots, monitors, checks, incidents, short links, click events (`ip_hash`, `user_agent`, `referrer`), audit/domain/outbox events, alert rules and deliveries, billing records, invitations, SSO/SCIM credentials. See `docs/data-policy.md` → PII Inventory. | Deployment-dependent. Single region; `Organization.data_residency` is **advisory only and unenforced**. | **Active.** Self-hosted in `docker-compose.yml` (`postgres:17`, no host port mapping). Production expected to be a **managed Postgres** — the vendor is then whoever operates it (AWS RDS, GCP Cloud SQL, etc.) and **must be named here by the operator**; this repo does not specify one. |
| **Redis** | Django cache (`CACHE_URL`) + Celery broker and result backend (`CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`). | Cached short-link resolution payloads (`shortlink:<code>`: destination URL, org id, status, click count — TTL 3600); DRF throttle counters; idempotency records; **queued Celery job payloads** (task arguments, which reference tenant object ids). Transient; not backed up. | Deployment-dependent. Same region as the app. | **Active.** Self-hosted in compose (`redis:7`, **no auth configured** — **dev only**; production must use `requirepass` / ACL or a managed Redis with auth and TLS). |
| **MinIO / object storage** | None. | **None.** | N/A | **Declared but not integrated.** `docker-compose.yml` defines a `minio` service (ports 9000/9001) and a `minio-data` volume, but **no application code reads or writes it**. `harvest/settings.py` defines only a `staticfiles` storage backend (WhiteNoise); there is no default storage. No customer data reaches it. It is unused scaffolding — remove it from compose or wire it up, but do not represent it as a storage tier. |
| **SMTP provider** | Outbound email: alert delivery, email verification, invitations. | **Recipient email address** (PII) + **alert payloads** (`json.dumps(payload)` — monitor/incident detail, which reflects the customer's monitored URLs). Subject line is `[Harvest] <event_type>`. | Provider-dependent. Not configured in-repo. | **Active in production, configured by the operator.** Set via `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS` / `EMAIL_USE_SSL`. When `DJANGO_PRODUCTION=1`, TLS or SSL is **required** (boot fails otherwise); defaults are port `587` + `EMAIL_USE_TLS=True`. Outside production, `EMAIL_BACKEND` defaults to Django's console backend (nothing sent). |
| **Sentry (or compatible)** | Queryable error tracking for web + Celery. | Exception stacks, request metadata; `send_default_pii=False`. | Provider-dependent. | **Required when `DJANGO_PRODUCTION=1`** (`SENTRY_DSN`). No-op in local/dev when unset. |
| **Payment processor** | None. | **None.** No PAN, no cardholder data. | N/A | **Simulated — not integrated.** `billing/gateway.py` is a `SimulatedGateway` returning deterministic results; `PaymentMethod.token` holds a `secrets.token_hex` value, `brand`/`last4` are defaults (`visa`/`4242`). No Stripe, Adyen, or Braintree connection exists. Harvest is not in PCI scope because it never receives card data. A real processor plugging into this seam **must be added to this register**. |

## Customer-Directed Outbound Egress

These are **not Harvest subprocessors in the strict sense** — Harvest does not select them, contract with them, or send them data on its own initiative. The *customer* configures a `NotificationChannel` or `AlertRule` naming a destination, and Harvest delivers to it at the customer's instruction. The customer is the controller of that flow and is responsible for their own relationship with these providers.

They are listed here for transparency, because data does leave Harvest's boundary to reach them.

| Destination | Purpose | Data categories | Region | Status |
|---|---|---|---|---|
| **Slack** | Customer-configured incoming webhook (`NotificationChannel.kind = slack`). | Alert text: `[Harvest] <event_type>: <json payload>` posted as `{"text": …}`. | Wherever the customer's workspace lives. | **Active if configured by the customer.** Webhook URL stored in `NotificationChannel.config` — **in plaintext**. |
| **Discord** | Customer-configured webhook. | Same alert text, as `{"content": …}`. | Customer-determined. | **Active if configured.** Plaintext URL. |
| **Microsoft Teams** | Customer-configured webhook. | Same alert text, as a `MessageCard`. | Customer-determined. | **Active if configured.** Plaintext URL. |
| **PagerDuty** | Customer-configured Events API v2 (`event_action: trigger`). Defaults to `https://events.pagerduty.com/v2/enqueue` when no URL is set. | Alert summary, `source: harvest`, `severity: error`. | PagerDuty-determined. | **Active if configured.** Routing key stored in `config` — **plaintext**. |
| **Generic webhook** | Customer-supplied URL (`NotificationChannel.kind = webhook`, or an `AlertRule.destination` starting `http://`/`https://`). | Raw JSON alert payload. Signed with `X-Harvest-Signature: sha256=…` (HMAC keyed on `HARVEST_WEBHOOK_SIGNING_KEY`, falling back to `SECRET_KEY` only when unset). | Customer-determined. | **Active if configured.** |
| **SIEM endpoint** | Customer-configured `audit.SiemStream.endpoint_url`; audit events streamed by the `stream-audit-to-siem` beat task (every 120s). | **Audit trail** — event type, actor reference, target, and `payload` JSON. | Customer-determined. | **Active if configured.** URL may embed a token; stored plaintext. |
| **SMS gateway** | `NotificationChannel.kind = sms` via `HARVEST_SMS_GATEWAY` callable. | Payload + channel config when a gateway is configured. | Provider-determined. | **Fail-closed when unset** — delivery raises rather than silently succeeding. No Twilio adapter ships by default. |

### Egress controls

All outbound webhook delivery goes through `alerts/services.py: _post_webhook`, which applies the same SSRF controls as the fetcher — `resolve_and_validate()` rejects private, loopback, link-local, and cloud-metadata targets, and the connection is opened to a pinned validated IP. **A customer cannot use a notification channel to make Harvest reach internal infrastructure.** See `docs/security-review.md` → T1 and `docs/adr/ADR-0013-ssrf-pinned-ip.md`.

Delivery is signed (`X-Harvest-Signature`), retried with exponential backoff capped at 3600s, and dead-lettered after 6 attempts.

### Third-party fetch targets are not subprocessors

Harvest fetches URLs its customers nominate (monitors, feeds, sitemaps, crawls) and short-link destinations resolve to third-party sites. Those origins receive an HTTP request from Harvest's infrastructure bearing a `HarvestBot/1.0` user agent, and — for `/r/<code>/` redirects — the end user's browser reaches them directly. These origins are not processing data on Harvest's behalf; they are the subject of the observation. They are out of scope for this register.

## Maintaining This Register

Add a row when any of the following happens. Each is a real change to who touches customer data:

- A real payment processor replaces `SimulatedGateway`.
- Object storage is wired up (any code writing to MinIO/S3).
- A specific managed Postgres or Redis provider is chosen for production.
- A named SMTP provider is adopted.
- An SMS gateway is actually implemented.
- A named APM/log-aggregation vendor is adopted beyond the required `SENTRY_DSN` sink (JSON stdout logging remains the local baseline).
