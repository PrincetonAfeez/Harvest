# Security Review And Threat Model

> **This is an internal security review conducted by the team that implemented the system. It is not an independent assessment.**
>
> **A third-party penetration test has not been performed.** No external security firm has assessed Harvest. No red-team exercise has been run. The controls below were designed, implemented, and reviewed by the same people, which is precisely the arrangement an independent test exists to check. Where this document cites a test file as evidence, that test was written by the implementer of the control it covers — it demonstrates the control behaves as its author intended, not that the control resists an adversary who did not write it.
>
> Read the [Known Gaps / Accepted Risk](#known-gaps--accepted-risk) section before drawing any conclusion about Harvest's security posture from this document.

## Assets

| Asset | Where it lives | Why it matters |
|---|---|---|
| Customer tenant data | PostgreSQL, all `organization`-scoped tables | Cross-tenant disclosure is the highest-severity outcome in a multi-tenant SaaS |
| API keys | `organizations.OrganizationAPIKey.key_hash` | Full org-scoped API access |
| Session cookies | Browser ↔ `web` | Full user access |
| SSO signing secrets | `accounts.SSOConnection.signing_secret` (plaintext) | Forging an assertion grants org access |
| SCIM tokens | `accounts.ScimToken.token_hash` | Directory provisioning access |
| Notification channel credentials | `alerts.NotificationChannel.config` (**plaintext**) | Slack/Discord/Teams webhook URLs are bearer credentials |
| Internal network / cloud metadata | The infrastructure the fetcher runs on | Harvest fetches attacker-influenced URLs by design — this is its core risk |
| `SECRET_KEY` | Environment | Signs sessions and outbound webhook HMACs (`alerts/services.py: _webhook_secret`) |
| Harvest's domain reputation | The `/r/<code>/` shortener | Abuse burns the redirect domain for every customer |

## Trust Boundaries

1. **Public internet → Harvest web tier.** Unauthenticated: `/r/<code>/`, customer custom domains, `/status/<slug>/`, `/hb/<token>/`, signup/verify, login.
2. **Authenticated tenant → other tenants.** The critical boundary. Every `/api/v1/` and `/` (web) request must be confined to one organization.
3. **Harvest → arbitrary third-party targets.** The fetcher, feed/sitemap pollers, and outbound webhooks connect to URLs that customers (or redirect chains) control. Traffic crosses *out* of the trust boundary and the response crosses back *in*.
4. **Harvest → internal network.** The boundary the fetcher must never cross. Enforced by SSRF controls, not by network segmentation in-repo.
5. **App → datastores.** Postgres and Redis are trusted; compose gives Postgres no host port mapping, but Redis has no auth configured in `docker-compose.yml`.

## Exposed Surfaces

| Surface | Route | Auth | Notes |
|---|---|---|---|
| Public redirect | `/r/<code>/` (`shortlinks/public_urls.py`) | **None** | Highest-volume unauthenticated path. Cache-first resolution. |
| Customer custom domains | Any verified host (`harvest.middleware.CustomDomainMiddleware` → `customdomains.urls`) | **None** | Host-header-driven urlconf switch. `go.acme.com/abc` resolves that org's link. |
| Abuse report | `/r/<code>/report/` | **None** | Public takedown intake. |
| Public status pages | `/status/<slug>/` (`statuspages/urls.py`) | **None** | Slug-addressed; discloses monitor state by design. |
| Heartbeat ingest | `/hb/<token>/` (`heartbeats/urls.py`) | **Token in URL** | Bearer-token-in-path. Token is the only credential. |
| Signup / verify | `/api/v1/auth/signup/`, `/api/v1/auth/verify-email/` | **None** | Account creation. |
| SSO login | `/api/v1/auth/sso/login/` | Assertion | `OIDC_JWT` (RS256/JWKS) in production; `SHARED_SECRET` HMAC refused when `DJANGO_PRODUCTION=1`. |
| Login | `/accounts/login/` (`accounts.views.ThrottledLoginView`) | Credentials | Session login with cache-backed throttle. |
| API | `/api/v1/*` | API key or session | `Authorization: Bearer hvst_...` (`api/authentication.py`) or session. Multi-org sessions require `X-Organization-Id`. |
| SCIM | `/api/v1/scim/v2/Users/` | `Bearer scim_...` | Directory sync (`accounts/api.py: ScimUsersView`); owner role blocked. |
| OpenAPI schema/docs | `/api/schema/`, `/api/docs/` | Staff (or open when `DEBUG`) | Gated via `IsAdminUser` outside DEBUG. |
| Ops | `/ops/healthz/`, `/ops/readyz/` | See gaps | Health probes. |
| Django admin | `/admin/` | Staff session | Full data access. |

## Threat Model

STRIDE-flavoured. "Evidence" is the file implementing the control. "Residual risk" is what remains **after** the control — stated honestly, including where the honest answer is "unverified by anyone independent".

### T1 — SSRF via customer-supplied URLs (Information Disclosure / Elevation)

Harvest's core function is fetching URLs its customers name. An attacker submits `http://169.254.169.254/…` or a hostname that resolves internally, and Harvest fetches it from inside the network.

**Controls implemented** (`fetching/fetcher.py`):

- **Resolve once, validate *all* IPs, connect to a pinned IP.** `resolve_and_validate(hostname, port)` calls `getaddrinfo`, then rejects the request if **any** returned address is blocked — not just the first. This closes DNS round-robin bypasses.
- **Pinned connection.** `PinnedHTTPConnection` / `PinnedHTTPSConnection` open the socket to the validated IP while preserving the `Host` header and TLS SNI — closing the DNS-rebinding TOCTOU window between validation and connect.
- **Re-pin on every redirect hop.** Redirect targets repeat the full resolve-validate-pin cycle, so a public URL cannot 302 into the internal network.
- **Broad block list** (`ip_is_blocked`): private, loopback, link-local, multicast, reserved, unspecified, plus explicit cloud metadata addresses (`169.254.169.254`, `fd00:ec2::254`, `100.100.100.200` — AWS/GCP, EC2 IPv6, Alibaba).
- **Transitional IPv6 unwrapping** (`_decode_transitional`): IPv4-mapped, 6to4, and NAT64 (`64:ff9b::/96`) addresses are decoded to the embedded IPv4 *before* validation, defeating `::ffff:169.254.169.254`-style encodings.
- **Scheme allowlist, hop limit (10), connect/read/total timeouts, 2MB response cap** (`FetchPolicy`).
- **Outbound webhooks use the same path.** `alerts/services.py: _post_webhook` calls `resolve_and_validate` and connects pinned — a customer cannot point an alert webhook at internal infrastructure.

**Evidence:** `fetching/fetcher.py`, `alerts/services.py: _post_webhook`, `docs/adr/ADR-0013-ssrf-pinned-ip.md`, `docs/adr/ADR-0003-ssrf-policy.md`. Tests: `tests/test_ssrf_live.py` (real sockets against a local server: `test_redirect_to_internal_blocked_at_hop`, `test_loopback_blocked_by_default`, `test_streaming_size_cap_enforced`, `test_read_timeout_enforced`, `test_redirect_loop_hits_hop_limit`), `tests/test_fetcher_pinning.py`, `tests/test_fetcher.py`, `tests/test_security.py: test_fetcher_rejects_unsupported_scheme_directly`.

**Residual risk:** *Medium.* This is the most carefully built control in the codebase and has live-socket coverage — but it has never been tested by anyone who did not write it, and SSRF is exactly the class where novel encodings and parser differentials defeat author-written tests. Specific residuals: the block list is deny-list-based (a new cloud metadata endpoint is missed until added); `ip_is_blocked` relies on Python's `ipaddress` classification, so any divergence between it and the kernel's routing is a gap; `is_global` semantics vary across Python versions; and there is **no network-level egress filtering in-repo** — SSRF defence is entirely in application code, with no second layer if it fails.

### T2 — Cross-tenant data access (Information Disclosure / Elevation)

The defining risk of a multi-tenant SaaS. Every model carries `organization`; every read and write must be scoped.

**Controls implemented:**

- **`api/views.py: OrganizationScopedViewSet`** — base viewset scoping every queryset to `request_organization(self.request)`.
- **`api/permissions.py: OrganizationScopedPermission`** — `has_permission` gates mutations behind a mutation-capable role (`OWNER`/`ADMIN`/`ANALYST`); `has_object_permission` compares `obj.organization` against the request's organization for API keys, or requires a matching `Membership` for sessions. Suspended orgs are excluded.
- **`api/serializers.py: TenantScopedSerializer`** — scopes *relational field querysets* to the request org. This closes the second-order hole: without it, a caller could `POST` a foreign `url_asset` ID and have DRF happily validate it. Handles both direct `organization` FKs and `subscription__organization` indirection.
- **`api/authentication.py`** — API keys resolve to exactly one organization and set `request.organization`; suspended orgs are rejected at auth time.
- **`organizations/services.py: organization_for_user` / `workspace_for_user` / `require_mutation_role`** — the web tier's equivalent scoping, raising `PermissionDenied`.
- **Nested scoping** where the FK is indirect, e.g. `shortlinks/api.py: LinkVariantViewSet` filters on `short_link__organization` and re-validates `short_link.organization_id` on create.
- **Idempotency records are org-partitioned** (`api/idempotency.py`), so a key from one org cannot collide with another's.

**Evidence:** `api/views.py`, `api/permissions.py`, `api/serializers.py`, `api/authentication.py`, `api/tenancy.py`, `organizations/services.py`. Tests: `tests/test_security.py` (`test_session_user_cannot_read_other_org_asset`, `test_api_key_isolated_to_its_org`, `test_cross_tenant_mutation_blocked_for_all_resources`, `test_suspended_org_api_key_rejected`, `test_read_only_roles_cannot_mutate`, `test_idempotency_isolated_across_orgs`, `test_api_does_not_expose_api_keys`), `tests/test_tenancy_api.py`.

**Residual risk:** *Medium.* Isolation is enforced in application code, per-viewset — **there is no database-level defence** (no PostgreSQL row-level security, no per-tenant schema or connection). A single new viewset that forgets to subclass `OrganizationScopedViewSet`, or a serializer that skips `TenantScopedSerializer`, silently leaks across tenants with nothing behind it to catch the mistake. `TenantScopedSerializer` scopes only fields listed in `_TENANT_SCOPED_FIELDS`, so a new relational field must be added to that list — an easy omission. The API surface is large (40+ registered viewsets in `api/urls.py`); `test_cross_tenant_mutation_blocked_for_all_resources` covers a set of resources, not provably every route. Django admin (`/admin/`) bypasses all of this by design.

### T3 — Open redirect / phishing via the shortener (Spoofing / Repudiation)

`/r/<code>/` will redirect a member of the public to a customer-supplied destination. That is the product. It is also, unmanaged, a phishing laundromat that burns Harvest's domain reputation.

**Controls implemented** (`shortlinks/`):

- **Destination screening at creation and click time** (`services.py: screen_destination`): flags hostnames matching `FLAGGED_HOST_FRAGMENTS`, flags self-referential destinations pointing back at `HARVEST_PUBLIC_BASE_URL` (redirect-loop / reputation laundering), and honours per-org `DomainPolicy` blocks including subdomain suffix matching.
- **Interstitial** — flagged links set `require_interstitial` and render a warning page rather than redirecting silently.
- **Takedown** — `takedown_link()` sets status `DISABLED` and invalidates the cache; disabled links return **410 Gone**.
- **Public abuse reporting** — `/r/<code>/report/` → `AbuseReport`.
- **Reserved codes** — `RESERVED_CODES` prevents shadowing `admin`, `api`, `ops`, etc.
- **Unguessable codes** — `generate_code` uses `secrets.choice` over a 62-char alphabet.
- **Bot/unfurl classification** — `is_bot_user_agent` excludes bots from click counts, so a Slack unfurl does not burn a click limit.
- **Expiry and click limits** — `expires_at`, `max_clicks`, and the `expire-short-links` beat task (every 300s).

**Evidence:** `shortlinks/services.py`, `shortlinks/views.py`, `shortlinks/models.py`, `docs/adr/ADR-0015-shortener-abuse-controls.md`. Tests: `tests/test_shortlinks.py`, `tests/test_change_and_shortlinks.py`, `tests/test_security.py: test_shortener_flags_self_referential_destination`.

**Residual risk:** *High.* `FLAGGED_HOST_FRAGMENTS` is `{"malware", "phishing", "evil"}` — a literal substring match on three words. **This stops test fixtures, not attackers.** There is no reputation feed, no Google Safe Browsing integration, no URL scanning, no ML classification. Any real phishing destination (`acme-login-secure.example`) screens as `clean` and redirects without an interstitial. Screening at click time re-checks the same weak list. Takedown is manual and reactive, gated on someone filing an abuse report. Realistically, **the shortener will be abused and Harvest will rely on the reactive takedown path.** Customer custom domains partially contain reputation damage to the customer's own domain, but `/r/` on the Harvest apex is fully exposed.

### T4 — Authentication bypass (Spoofing / Elevation)

**Controls implemented:**

- **API keys are never stored raw** — `OrganizationAPIKey.hash_key` is SHA-256; `issue()` returns the raw key once and persists only `key_hash` + a display `prefix`. A database read (or a stolen backup) does not yield usable keys. Same design for `ScimToken.token_hash`.
- **Key format gate** — `authenticate()` requires the `hvst_` prefix and returns 401 with `WWW-Authenticate` on failure (not 403), via `authenticate_header`.
- **Suspended orgs rejected at auth** — the key lookup filters `organization__is_suspended=False`.
- **Per-org IP allowlisting** — `Organization.api_allowed_cidrs` enforced by `api/authentication.py: _ip_allowed` via `harvest.netutils.client_ip` (honors `HARVEST_TRUSTED_PROXY_COUNT`); empty list = allow all, and an unparseable client IP fails **closed**.
- **SSO assertions are cryptographically verified** — `accounts/sso.py: verify_assertion` uses HMAC-SHA256 over `f"{email}:{issued_at}"` keyed on the connection's own `signing_secret`, with `hmac.compare_digest` (constant-time) and a 300-second freshness window against replay. The module docstring is explicit that a bare caller-supplied email must never be trusted.
- **Session hardening** (`harvest/settings.py`): `SESSION_COOKIE_SECURE` / `CSRF_COOKIE_SECURE` (off only when `DEBUG`), `SECURE_SSL_REDIRECT` in production, HSTS 1 year with preload + subdomains, `X_FRAME_OPTIONS = "DENY"`, `SECURE_CONTENT_TYPE_NOSNIFF`, CSRF middleware enabled.
- **Boot-time secret check** — with `DJANGO_PRODUCTION=1`, the app refuses to start if `SECRET_KEY` is still `dev-only-change-me`.

**Evidence:** `api/authentication.py`, `organizations/models.py: OrganizationAPIKey`, `accounts/sso.py`, `harvest/settings.py`. Tests: `tests/test_security.py` (`test_api_keys_hashed_at_rest`, `test_suspended_org_api_key_rejected`, `test_web_mutation_requires_csrf`, `test_api_does_not_expose_api_keys`), `tests/test_tenancy_api.py`.

**Residual risk:** *High.* **There is no MFA anywhere** — a stolen password is full account access. API keys are hashed with **unsalted single-round SHA-256**; this is defensible for a 32-byte `secrets.token_urlsafe` value (high-entropy, not brute-forceable, and not a password) but leaves no work factor if the threat model changes. **API keys default to a 365-day `expires_at` and support `revoke()` / `rotate()`** (`organizations.models.OrganizationAPIKey`); operators must still enforce rotation policy operationally. `SSOConnection.signing_secret` is stored in plaintext — database read access forges assertions for any org (SHARED_SECRET mode is forbidden when `IS_PRODUCTION`). IP attribution depends on correct `HARVEST_TRUSTED_PROXY_COUNT` for the deployment. Heartbeat tokens in URL paths leak via logs and referrers.

### T5 — Credential brute force (Spoofing)

**Controls implemented:**

- **DRF throttling** (`harvest/settings.py` + `api/throttling.py`): `OrganizationRateThrottle` + `AnonRateThrottle` are the default classes. Rates: `organization` 600/min, `anon` **30/min**, `auth_anon` **20/min** (signup / verify / resend / SSO), `url_submission` 60/min, `shortlink_creation` 60/min — all env-overridable.
- `_OrgScopedThrottle.get_cache_key` keys by org, then user, and returns `None` for anonymous so requests fall through to `AnonRateThrottle`.
- Session surfaces: `ThrottledLoginView`, `ThrottledPasswordResetView` (5 resets / 15 min / IP), public `/r/` IP soft-cap (`HARVEST_REDIRECT_RATE_PER_MIN`), abuse-report form (10 / hour / IP).
- Django's `AUTH_PASSWORD_VALIDATORS` (similarity, min length, common-password, numeric) raise the floor on password quality.
- Constant-time comparison on SSO assertions (`hmac.compare_digest`); API key lookup is a hash equality check on an indexed column, not a string compare.

**Evidence:** `api/throttling.py`, `harvest/settings.py`, `api/authentication.py`, `accounts/sso.py`, `accounts/views.py`, `shortlinks/redirect.py`.

**Residual risk:** *Medium.* Session login uses `ThrottledLoginView` (cache-backed, keyed via `client_ip`). There is still no MFA (accepted non-goal). Throttle state lives in the Django cache; **production refuses to boot without `CACHE_URL`** (shared Redis), so LocMemCache cannot multiply limits across gunicorn workers in prod. A cache flush still resets counters. Per-IP caps remain weaker against distributed sources — edge CDN/WAF is still recommended.

### T6 — XXE / entity expansion via feed & sitemap XML (Denial of Service / Information Disclosure)

Harvest parses XML fetched from arbitrary third-party URLs — untrusted input by definition.

**Controls implemented** (`harvest/safexml.py`):

- **`defusedxml`** — `safe_fromstring` wraps `defusedxml.ElementTree.fromstring`, which blocks external entity resolution (XXE), entity expansion (billion laughs / quadratic blowup), and DTD retrieval.
- **10MB size cap** (`MAX_XML_BYTES`) checked on the encoded bytes *before* parsing, so an oversized document is rejected without being handed to the parser.
- **Error normalisation** — every parser exception becomes `MalformedXML`, so a parser-internal error cannot escape as an unhandled 500 or leak parser internals.
- **Upstream cap** — `FetchPolicy.max_response_bytes` (2MB) already truncates the response before XML parsing is reached, so the 10MB cap is a second layer.

**Evidence:** `harvest/safexml.py`, `fetching/fetcher.py: FetchPolicy`, `feeds/`, `sitemaps/`. Tests: `tests/test_ssrf_live.py: test_streaming_size_cap_enforced`, `tests/test_modules.py`.

**Residual risk:** *Low.* `defusedxml` is a well-established library used correctly, and the size cap is enforced pre-parse. The residual is the standard one: this defence is only as good as `defusedxml`'s maintenance, and any code path that reaches an XML parser **without** going through `safe_fromstring` is unprotected — nothing in CI enforces that `xml.etree` is never imported directly. Verify on every new parsing path.

### T7 — Secret exposure (Information Disclosure)

**Controls implemented:**

- API keys and SCIM tokens are stored **hashed**; raw values are returned once at issue and never persisted.
- `tests/test_security.py: test_api_does_not_expose_api_keys` asserts the API does not serialise key material.
- Configuration is environment-driven (`django-environ`); `.env` is git-ignored and `.env.example` carries no live values.
- Production boot refuses the default `SECRET_KEY` (`DJANGO_PRODUCTION=1`).
- `SSOConnection.signing_secret` is documented as never returned by the API.
- Outbound webhooks are HMAC-signed (`X-Harvest-Signature: sha256=…`), letting receivers verify authenticity.
- JSON structured logging (`harvest/settings.py: LOGGING`) with a request ID (`RequestIDMiddleware`) rather than ad-hoc print debugging.

**Evidence:** `organizations/models.py`, `accounts/models.py`, `harvest/settings.py`, `alerts/services.py: sign_payload`, `.gitignore`.

**Residual risk:** *High.* **Multiple secrets are stored in plaintext in the database**: `alerts.NotificationChannel.config` (Slack/Discord/Teams webhook URLs, PagerDuty routing keys — all bearer credentials), `AlertRule.destination`, `SiemStream.endpoint_url`, `SSOConnection.signing_secret` and `config`, `EmailVerification.token`. Invitation tokens are **hashed at rest** (SHA-256); plaintext is returned once at issue. There is **no field-level encryption, no KMS, and no vault integration** for channel secrets. Outbound webhook HMACs prefer `HARVEST_WEBHOOK_SIGNING_KEY` (required when `DJANGO_PRODUCTION=1`). `docker-compose.yml` requires secrets from the environment — never commit real values or use the compose file as a production template. See `docs/data-policy.md`.

### T8 — Denial of service / noisy neighbour (Denial of Service)

One tenant must not be able to exhaust shared capacity.

**Controls implemented:**

- **`organizations.QuotaPolicy`** — per-org hard ceilings: `max_url_assets` (10k), `max_monitors` (2k), `max_daily_fetches` (50k), `max_daily_bytes` (5GB), `max_short_links` (10k). Enforced by `organizations/services.py: ensure_can_create_url_asset` / `ensure_can_create_monitor` / `ensure_can_create_short_link` / `ensure_daily_fetch_budget`, surfaced as HTTP 429 with a `quota_exceeded` code and the offending dimension (`api/views.py: _quota_response`).
- **`UsageLedger`** — per-org/day metering, with a race-tolerant increment path.
- **API throttling** — `api/throttling.py` (see T5).
- **Fair scheduling** — `monitoring/services.py: claim_due_monitors` uses `select_for_update(skip_locked=True)` ordered by `organization_id, next_check_at`, and applies **fire-once catch-up**: `next_check_at` always advances from *now*, so a backlog cannot stack and a stalled tenant cannot flood the queue on recovery. Jitter spreads thundering herds.
- **Fetch resource caps** — `FetchPolicy` connect/read/total timeouts, 2MB response cap, 10-hop redirect limit.
- **Reaper tasks** — `reap-stuck-monitors`/`-feeds`/`-sitemaps` release rows stuck `in_progress`.
- **Alert delivery backoff** — exponential backoff capped at 3600s, dead-lettered after 6 attempts (`alerts/services.py`), plus suppression windows and dedupe keys.
- **Cache-first redirect resolution** — O(1) on the hot path (`docs/adr/ADR-0018-cache-invalidation.md`).
- **`Organization.is_suspended`** — kill switch for an abusive tenant.

**Evidence:** `organizations/models.py`, `organizations/services.py`, `api/throttling.py`, `api/views.py`, `monitoring/services.py`, `fetching/fetcher.py`, `alerts/services.py`, `docs/adr/ADR-0011-quotas-fair-scheduling.md`, `docs/adr/ADR-0014-due-time-dispatcher.md`. Tests: `tests/test_scheduler.py`, `tests/test_performance.py`, `tests/test_monitoring.py`.

**Residual risk:** *Medium.* Quotas are **row-count ceilings, not concurrency or CPU limits** — an org within every quota can still saturate workers with slow fetches, since all tenants share one Celery queue with no per-tenant concurrency cap or priority. Daily fetch budgets are reserved under a `QuotaPolicy` row lock before outbound I/O. `/r/<code>/` is unauthenticated but **IP soft-throttled** (`HARVEST_REDIRECT_RATE_PER_MIN`, default 120/min via `shortlinks.redirect._redirect_rate_limited`). Auth APIs use `AuthAnonRateThrottle` + global `AnonRateThrottle`. Heartbeat ingest (`/hb/<token>/`) rate-limits by token+IP. Public status pages remain unauthenticated. Production requires shared Redis (`CACHE_URL`); LocMemCache is refused when `DJANGO_PRODUCTION=1`. Edge CDN/WAF is still recommended; app-layer limits are a backstop, not a substitute for L7 protection.

## Known Gaps / Accepted Risk

Listed honestly. These are current, real, and unmitigated.

| # | Gap | Impact | Status |
|---|---|---|---|
| 1 | **No third-party penetration test.** No independent security assessment of any kind has been performed. Every control above was reviewed only by its implementers. | Unknown unknowns. The confidence expressed in this document is self-assessed and should be discounted accordingly. | **Accepted** |
| 2 | **No MFA.** No TOTP, WebAuthn, or any second factor for any account, including owners and Django admin. | A stolen or phished password is complete account takeover. | **Accepted** |
| 3 | **SSO SHARED_SECRET mode is dev-only.** Production OIDC path (`OIDC_JWT`) verifies RS256 ID tokens against JWKS (cached document or live `config.jwks_uri` via PyJWKClient). `SHARED_SECRET` HMAC mode is refused when `DJANGO_PRODUCTION=1`. | Live IdP drill: `docs/sso-idp-verification.md` + `tests/test_framework_audit_remediation.py::test_remote_jwks_uri_verifies_id_token`. | **Closed** (SHARED_SECRET remains for local/dev) |
| 4 | **Notification channel secrets stored in plaintext.** `alerts.NotificationChannel.config` holds webhook URLs and routing keys as a plain `JSONField`. Same for `SSOConnection.signing_secret`/`config`, `AlertRule.destination`, `SiemStream.endpoint_url`, `EmailVerification.token`. (Invitation tokens are hashed.) No field-level encryption / KMS. | Database read access or a stolen backup exposes customer webhook credentials. | **Accepted** |
| 5 | **Single region.** No multi-region deployment, no hot standby, no PITR (WAL archiving unconfigured). | Region loss = extended manual outage; RPO up to 24h. See `docs/dr-plan.md`. | **Accepted** |
| 6 | **Login rate-limiting.** Remediated via `accounts.throttling.ThrottledLoginView` + lockout. Production requires `CACHE_URL` (shared Redis). | Residual: cache flush resets counters; LocMemCache only outside production. | **Closed** |
| 7 | **Shortener screening is heuristic.** Expanded host fragment/nested-shortener blocklist; still no Safe Browsing reputation feed. | Real phishing destinations may still pass. Reliance on reactive takedown. | **Open** |
| 8 | **Tenant isolation is application-layer only.** No PostgreSQL RLS or schema separation; a viewset that forgets `OrganizationScopedViewSet` leaks with no backstop. | Cross-tenant disclosure from a single omission in a 40+ viewset surface. | **Accepted** |
| 9 | **Billing is simulated.** `billing/gateway.py` is `SimulatedGateway`; no real processor, no PCI scope, no PAN. | No card risk today — but the integration seam is untested against a real processor. | **Simulated by design** |
| 10 | **SMS delivery requires `HARVEST_SMS_GATEWAY`.** Unconfigured SMS channels fail closed (raise) instead of silent success. | No Twilio adapter ships by default. | **Fail-closed / known** |
| 11 | **Trusted-proxy IP attribution.** `harvest.netutils.client_ip` + `HARVEST_TRUSTED_PROXY_COUNT` used by API allowlist, login throttle, and heartbeats. | Misconfigured proxy count still wrong; must be set per deployment. | **Closed** |
| 12 | **No egress network filtering.** SSRF defence is entirely application-layer. | No second layer if the fetcher's validation is bypassed. | **Accepted** |
| 13 | **Ops and admin endpoints.** `/ops/healthz/`, `/ops/readyz/` and `/admin/` exposure depends on deployment-level network policy not described in this repo. | Admin is full data access; health endpoints may disclose internals. | **Open — verify per deployment** |
| 14 | **SAST / dependency scanning in CI.** `bandit`, `pip-audit`, Dependabot, and hash-pinned `requirements.lock` are in CI. | Residual: no secret scanning. | **Closed** |
| 15 | **Webhook HMAC signing key.** `HARVEST_WEBHOOK_SIGNING_KEY` required when `DJANGO_PRODUCTION=1`; falls back to `SECRET_KEY` only outside production. | Keep dedicated key in all shared/staging envs too. | **Closed in production** |
| 16 | **Retention sweeps.** `ops.tasks.cleanup_expired_artifacts` enforces snapshot/event/audit windows — see `docs/data-policy.md`. | Confirm beat schedule in every deployment. | **Closed** |
| 17 | **Redis has no auth in `docker-compose.yml`.** | Local dev only, but the file must not be used as a production template. | **Accepted (dev)** |

## Review Log

| Date | Reviewer | Scope | Outcome |
|---|---|---|---|
| 2026-07-16 | Implementing team (internal) | Full threat model: T1–T8. Assets, trust boundaries, exposed surfaces, control inventory against code. | Documented. 17 gaps recorded above (6 open, 9 accepted, 2 simulated-by-design). **No independent verification.** |
| _(not scheduled)_ | Third-party pentest | — | **Never performed.** |

Add a row per review. A review that finds nothing should say so explicitly and name what it looked at — an empty finding list without a stated scope is not a review.


## Update — 2026-07-16 (post-remediation)

Changes since the review above, and what they do and do not close:

| Gap | Status |
|---|---|
| SSO verification was HMAC-vs-shared-secret | **Closed for code path.** `OIDC_JWT` verifies RS256 ID tokens against cached JWKS or live `config.jwks_uri` (`PyJWKClient`). HTTP JWKS stand-in covered by `test_remote_jwks_uri_verifies_id_token`; Keycloak compose profile + `verify_sso_idp` for operator drills (`docs/sso-idp-verification.md`). `SHARED_SECRET` remains for dev only. |
| Supply chain unpinned | **Closed.** `requirements.lock` pins 79 packages with 769 hashes; Dockerfile and CI install with `--require-hashes`, and CI fails if the lock drifts from `requirements.in`. |
| No automated SAST | **Closed.** `bandit` runs in CI (`-ll`, high+medium). Current state: 0 High, 0 Medium (one B104 false positive on a hostname comparison is suppressed inline with justification at `harvest/middleware.py`). |
| No independent penetration test | **STILL OPEN — cannot be closed internally.** Scope and rules of engagement are now written and bookable: [pentest-scope.md](pentest-scope.md). This remains the single highest-value outstanding security action; the two Criticals found in the prior pass were authored by the same party that had previously reviewed the code. |
| Notification channel secrets in plaintext JSONField | Still open, accepted and documented. |
| No MFA | Still open, now recorded as an accepted product non-goal (Harvest.md Product Non-Goals). |

### Review log

| Date | Reviewer | Scope | Outcome |
|---|---|---|---|
| 2026-07-16 | Implementing team (internal) | Full application | 2 Critical (auth bypass, secret in tree), 5 High — all remediated with regression tests |
| 2026-07-16 | Implementing team (internal) | Re-audit post-remediation | 0 Critical, 0 High, 3 Medium — 2 remediated (lock, OIDC); pentest remains open |
| 2026-07-20 | Implementing team (internal) | Authz/tenancy/billing/DNS/SCIM/invites remediation (F01–F30) | Critical/High authz holes closed in code; pentest still open; docs realigned |
| _pending_ | **Third party (not yet engaged)** | See pentest-scope.md | — |
