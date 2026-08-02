# API Versioning And Deprecation Policy

## Current State

**`v1` is the only version. Nothing is deprecated. No version has ever been sunset.**

| Fact | Detail |
|---|---|
| Versions live | `v1` only |
| Mount point | `path("api/v1/", include("api.urls"))` in `harvest/urls.py` |
| Deprecated endpoints | None |
| Sunset dates announced | None |
| OpenAPI schema | `/api/schema/` (staff-only when not `DEBUG`; open in DEBUG) |
| Interactive docs | `/api/docs/` (Swagger UI) |
| Schema version string | `SPECTACULAR_SETTINGS["VERSION"] = "1.0.0"` in `harvest/settings.py` |

Everything below is the policy for when that changes. It is a commitment, not a description of past practice — there is no deprecation history to point to.

## Versioning Scheme

**URL-path versioning.** The version is a path segment: `/api/v1/<resource>/`.

Chosen over header or query-parameter negotiation because it is visible in logs, curl commands, and bug reports; it is cacheable and routable without inspecting headers; and a client cannot fall into a different version by omitting something. The cost is that the version appears in every URL a customer hard-codes — accepted, because that explicitness is the point.

The path version is **major-only**. There is no `/api/v1.2/`. Additive changes ship into `v1` without a version bump (see below). `SPECTACULAR_SETTINGS["VERSION"]` (`1.0.0`) documents the schema revision and is **not** part of the URL contract — clients must not parse it to select behaviour.

Note that DRF's built-in versioning classes are not configured in `REST_FRAMEWORK`; versioning is purely the URL mount in `harvest/urls.py`. There is no `request.version` to branch on, which is deliberate — see [Why Not In-Place Breaking Changes](#why-not-in-place-breaking-changes).

## What Counts As A Breaking Change

The test is: **would a correctly-written existing client, making the same request it makes today, get a different or failing result?** If yes, it is breaking.

### Additive — ships into `v1`, no new version

- Adding a **new endpoint** or a new action on an existing viewset.
- Adding a **new field to a response.** Clients must ignore unknown fields.
- Adding a **new optional request field or query parameter** with a backward-compatible default.
- Adding a new **enum value to a response** field, *provided* clients are documented to tolerate unknown values. (Adding one to a *request* enum is additive; **removing** one is breaking.)
- Adding a new **optional** header.
- Relaxing a validation rule so previously-rejected input is now accepted.
- Raising a rate limit or quota ceiling.
- Performance changes, bug fixes that bring behaviour in line with documented behaviour.
- Adding a new error **detail** field inside the existing error envelope (`api/exceptions.py: harvest_exception_handler`).

### Breaking — requires a new version path

- **Removing or renaming a response field.** Including fields a client "shouldn't" depend on.
- **Removing or renaming an endpoint**, or changing its path.
- **Changing a field's type** — `int` → `string`, scalar → object, nullable → non-nullable or vice versa.
- **Changing a field's semantics** while keeping its name and type. The most dangerous class, because no client-side type check catches it.
- **Making an optional request field required**, or adding a new required field.
- **Changing a default value** in a way that alters behaviour for a request that omits the parameter.
- **Changing authentication or authorization** — new required scheme, narrowing which roles may call an endpoint, changing what an API key may do (`api/authentication.py`, `api/permissions.py`).
- **Changing an HTTP status code** for an existing outcome, or restructuring the error envelope.
- **Tightening validation** so previously-accepted input is rejected.
- **Changing pagination** semantics or the cursor format (`api/pagination.py: HarvestCursorPagination`).
- **Changing default ordering**, where clients may rely on it.
- **Removing an enum value** a response could previously return, or one a request could previously send.
- **Lowering a rate limit or quota default** (`REST_FRAMEWORK.DEFAULT_THROTTLE_RATES`, `organizations.QuotaPolicy`) — a client operating within the old limit starts getting 429s.

### Grey areas, resolved explicitly

- **A field that was always `null` now returns a value.** Additive.
- **A bug fix that changes output.** If clients could reasonably have coded against the buggy behaviour, treat it as breaking and version it. If the behaviour was plainly wrong and undocumented, ship it in `v1` and note it in release notes. Bias toward treating it as breaking.
- **New `beat`-driven background behaviour** that changes when a resource's fields update. Not an API break, but announce it if it changes observable timing.

## Policy

1. **Breaking changes ship as a new version path.** `v2` mounts alongside `v1` at `path("api/v2/", ...)`. Both serve simultaneously — `v1` is never mutated in place to accommodate `v2`.
2. **Additive changes ship into the current version** without announcement beyond release notes and a refreshed `/api/schema/`.
3. **A new major version is a last resort.** Two versions is two code paths, two test surfaces, and two things to keep tenant-scoped. Prefer an additive design — a new field, a new optional parameter, a new endpoint — over a breaking redesign.
4. **The OpenAPI schema is the contract.** `/api/schema/` is generated from the code by `drf_spectacular`, so it cannot silently drift from the implementation. A change not reflected in the schema is not shipped.

### Why not in-place breaking changes

Harvest issues long-lived API keys with **no expiry and no rotation mechanism** (`organizations.OrganizationAPIKey`; see `docs/security-review.md` → T4). Integrations built against `v1` will run unattended for years, and Harvest has no reliable way to compel a client to upgrade — or, in many cases, to identify who to contact. Silently changing `v1` under those clients breaks production integrations with no warning and no rollback available to the customer. The version path is the only honest place to make a break visible.

## Deprecation Process

Four stages. No stage is skipped, including for the first deprecation.

### 1. Announce

Before anything is marked deprecated in the API, publish what is being deprecated, what replaces it, and the sunset date. The replacement must **already be live** — never announce a deprecation whose successor is not yet shippable.

### 2. Signal in the response

Deprecated endpoints return two standard headers on every response:

| Header | Value | Reference |
|---|---|---|
| `Deprecation` | The date the endpoint became deprecated, as an IMF-fixdate — e.g. `Deprecation: Wed, 01 Jul 2026 00:00:00 GMT` | RFC 9745 |
| `Sunset` | The date the endpoint stops working, same format — e.g. `Sunset: Thu, 01 Jan 2027 00:00:00 GMT` | RFC 8594 |

Optionally accompanied by a `Link` header with `rel="deprecation"` or `rel="successor-version"` pointing at the migration documentation.

The endpoint is also marked deprecated in the OpenAPI schema (`@extend_schema(deprecated=True)`), so `/api/docs/` shows it and generated clients emit a warning.

**Headers are machine-readable and must be the primary signal.** A deprecation announced only in release notes is not announced — assume nobody read them.

### 3. Support for a minimum of 6 months

**Minimum six months between the `Deprecation` date and the `Sunset` date.** During this window the deprecated endpoint continues to work exactly as before — deprecation is not permission to degrade it. No quiet behaviour changes, no throttling it toward death, no removing fields from it. It works or it is sunset; there is no middle state.

Six months is a floor, not a target. A version-wide sunset affecting every integration warrants **12 months or more**. Widely-used endpoints warrant longer than obscure ones.

### 4. Remove

At or after the `Sunset` date, the endpoint is removed and returns **410 Gone** — not 404. A 404 is indistinguishable from a typo; a 410 tells the client the resource existed and is deliberately gone.

Removing a whole version path removes it from `harvest/urls.py`. Removal is itself a release-noted event.

## Sunsetting A Whole Version

When `v1` is eventually retired:

1. `v2` ships and is documented; `v1` and `v2` run side by side.
2. `v1` responses carry `Deprecation` and `Sunset` headers.
3. Minimum **12 months** for a version-wide sunset — double the endpoint-level floor, because migrating an entire integration is not the same as swapping one call.
4. `v1` is removed; the path returns 410.

`v1` has no sunset date and none is planned.

## Deprecation Log

**Empty. Nothing in the Harvest API has ever been deprecated or removed.**

| Endpoint / version | Deprecated on | Sunset on | Replacement | Status |
|---|---|---|---|---|
| _(none)_ | — | — | — | — |

One row per deprecation, added at stage 1 (announce) — not at removal. The log is the record customers can check; it is only useful if it is written before the fact.
