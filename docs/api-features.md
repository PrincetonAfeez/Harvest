# Harvest API — Feature Endpoints (Tiers 0–3)

All endpoints are under `/api/v1/`. Auth: `Authorization: Bearer hvst_...` (org-scoped
API key) or a first-party session. List endpoints use cursor pagination and return
`{"next", "previous", "results": [...]}`. Errors use the envelope
`{"error": {"code", "message", "request_id", "details"}}`.

> Simulated seams: payments, SSO/IdP, SMS, GeoIP, ACME/TLS issuance, and AI
> summaries are deterministic stubs today — the request/response contracts below
> are stable; only the provider adapter changes for production.

---

## Tier 0 — Accounts & Billing

### Signup & onboarding (public)
| Method | Path | Body | Notes |
|---|---|---|---|
| POST | `/auth/signup/` | `{email, password, organization}` | Creates user + org + workspace + owner + **free** subscription; sends email verification. `201` |
| POST | `/auth/verify-email/` | `{token}` | Marks the email verified. `200` |
| GET | `/auth/onboarding/` | — | Activation checklist: `{verified_email, added_url, created_monitor, invited_teammate, created_alert, progress, complete}` |

### SSO & SCIM
| Method | Path | Body / Auth | Notes |
|---|---|---|---|
| POST | `/auth/sso/login/` | `{email}` | Simulated assertion consumer; JIT-provisions by email domain against an `SSOConnection`; opens a session |
| POST | `/scim/v2/Users/` | `{userName, active, role}` + `Authorization: Bearer scim_...` | Directory provision/deprovision |

### Billing
| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/plans/` | — | Public plan catalogue (free/pro/business) |
| GET | `/subscription/` | — | Current subscription (auto-creates a free one) |
| POST | `/subscription/change_plan/` | `{plan: "pro"}` | Switch plan; applies the plan's quota limits |
| POST | `/subscription/cancel/` | `{at_period_end: true}` | Cancel |
| POST | `/subscription/payment_method/` | `{brand, last4, token}` | Attach a (simulated) card. Tokens containing `declined`/`insufficient` fail |
| GET | `/invoices/` | — | Issued invoices with line items + overage |

---

## Tier 1 — Monitoring, Links & Content depth

### Monitors (extended)
`POST /monitors/` accepts `monitor_type`: `http` (default), `keyword`, `ssl_cert`, `tcp`, `dns`.
- `keyword` → `{keyword, keyword_should_be_present}`
- `ssl_cert` → `{cert_expiry_warn_days}` (DEGRADED as expiry nears, DOWN when expired)
- `tcp` → `{target_port}`
- `dns` → `{expected_dns_value}`

### Heartbeats (dead-man's switch)
| Method | Path | Notes |
|---|---|---|
| GET/POST | `/heartbeats/` | CRUD; each has a `ping_token`, `period_seconds`, `grace_seconds` |
| GET | `/hb/<ping_token>/` | **Public** ping endpoint your cron calls; missing pings mark the heartbeat DOWN and emit an event |

### On-call & maintenance
`/maintenance-windows/`, `/oncall-schedules/`, `/oncall-members/`, `/escalation-policies/`,
`/escalation-steps/` — alert routing resolves the current on-call and suppresses during windows.

### Notification channels
| Method | Path | Body | Notes |
|---|---|---|---|
| GET/POST | `/notification-channels/` | `{name, kind, config}` | `kind`: `email/webhook/slack/discord/teams/pagerduty/sms`; `config` holds `url`/`email`/`routing_key`. Reference it from an `AlertRule.channel` |

### Short links (extended)
| Method | Path | Notes |
|---|---|---|
| POST | `/link-variants/` | `{short_link, destination_url, weight, target_device, target_country}` — A/B + geo/device targeting |
| GET | `/short-links/{id}/qr/` | SVG QR of the public short URL |
| POST | `/short-links/{id}/utm/` | `{source, medium, campaign, term, content}` → composed UTM URL |

### Custom domains
| Method | Path | Notes |
|---|---|---|
| GET/POST | `/custom-domains/` | `{domain}`; response includes `expected_txt_record` |
| POST | `/custom-domains/{id}/verify/` | Simulated DNS verify → issues (simulated) TLS. Verified domains route their org's short links |

---

## Tier 2 — Status pages, analytics, reports

| Method | Path | Notes |
|---|---|---|
| GET/POST | `/status-pages/`, `/status-page-components/` | Build a status page from monitors |
| GET | `/status/<slug>/` | **Public** status page (HTML) |
| GET | `/status/<slug>/badge.svg` | **Public** embeddable status badge |
| GET | `/analytics/?short_link=<id>` | Click aggregates: `{total, by_device, by_country, by_day}` |
| GET | `/click-rollups/` | Raw daily rollups |
| GET/POST | `/scheduled-reports/` | `{name, report_type: uptime/usage/links, cadence, recipients}` |
| POST | `/scheduled-reports/{id}/run_now/` | Generate + email immediately |
| GET/POST | `/tags/`, `/collections/` | Organize URL assets |

---

## Tier 3 — Enterprise & DX

| Method | Path | Notes |
|---|---|---|
| GET | `/audit-events/` | Org audit trail |
| GET | `/audit-events/export/` | JSON compliance bundle |
| GET/POST | `/siem-streams/` | `{endpoint_url}` — audit events streamed to your SIEM |

**API IP allowlist:** set `Organization.api_allowed_cidrs` (e.g. `["203.0.113.0/24"]`);
requests from other IPs get `401`. Empty = allow all.

**CLI:** `HARVEST_API_KEY=hvst_... bin/harvest assets|submit <url>|monitors|plans|usage`.

**SDKs / Terraform:** generate from the OpenAPI schema at `/api/schema/` (drf-spectacular);
the API-key security scheme is documented there.
