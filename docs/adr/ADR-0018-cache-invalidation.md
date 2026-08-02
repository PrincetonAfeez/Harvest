# ADR-0018: Short-Link Resolution Is Cache-First With Write-Through Invalidation

Short-link resolution reads a cached payload keyed `shortlink:<code>` (TTL 3600) so the public redirect is O(1) and never touches Postgres on a hit. Every write to a `ShortLink` invalidates that key: a `post_save`/`post_delete` signal covers ORM instance saves, and call sites that use queryset `.update()` invalidate manually because `.update()` bypasses signals. Correctness of the redirect target is immediate; click-count and click-limit enforcement are eventually consistent within the TTL.

## Status

Accepted.

## Context

`/r/<code>/` is the highest-volume unauthenticated path in Harvest (`shortlinks/public_urls.py`). It must resolve in constant time under click floods, and it must not put a database read in front of every redirect.

`shortlinks/services.py` resolves through a small denormalised payload rather than the model:

- `_payload(link)` projects only what the redirect needs: `id`, `organization_id`, `destination`, `redirect_status`, `status`, `expires_at`, `require_interstitial`, `max_clicks`, `click_count`, `has_variants`.
- `resolve_short_link(short_code)` reads `cache.get(cache_key(short_code))` first and returns on a hit. On a miss it does one `select_related("organization")` query, populates the cache with `timeout=CACHE_TTL` (3600), and returns.
- `cache_key(code)` is `f"shortlink:{code}"`.
- `create_short_link` writes the payload through on creation, so a freshly created link is warm.

A cached projection is only correct if every mutation invalidates it. `ShortLink` is mutated from several places with different write mechanics:

- `takedown_link()` sets status `DISABLED` via `.save()`.
- `record_click()` increments `click_count` via `.update()` with an `F()` expression, then may flip `status` to `EXPIRED` via `.save()`.
- `expire_short_links` (beat task, every 300s) expires links past `expires_at`.
- `shortlinks/api.py: LinkVariantViewSet.perform_create` sets `has_variants` via `.update()`.
- Admin edits and any future call site.

Enumerating those call sites and invalidating at each is a maintenance trap: the failure mode of a missed call site is a stale redirect — a disabled or taken-down link continuing to send traffic to a flagged destination for up to an hour. That is an abuse-response failure (`docs/adr/ADR-0015-shortener-abuse-controls.md`), not a cosmetic one.

Two mechanics constrain the solution:

1. **Django signals do not fire for queryset `.update()`.** `.update()` compiles to a single SQL `UPDATE` and never instantiates a model, so `post_save` is not sent. Any `.update()` on `ShortLink` is invisible to a signal-based scheme.
2. **Django's signal registry holds weak references by default.** A receiver that is a local closure or bound method with no other strong reference is garbage-collected and silently stops firing — no error, just a signal that no longer invalidates.

## Decision

**Cache-first resolution with write-through invalidation, layered:**

1. **Signals as the default net.** `shortlinks/apps.py: ShortlinksConfig.ready()` connects `_invalidate_shortlink_cache` to `post_save` and `post_delete` on `ShortLink`, with `dispatch_uid` (`shortlink_cache_save` / `shortlink_cache_delete`) to make connection idempotent across double-imports of `ready()`. Any ORM instance save or delete — from services, admin, shell, or tests — invalidates without the author thinking about it.

2. **`weak=False` on both connections.** The receiver is a module-level function, but the connection is made explicitly non-weak. **A previous implementation used a local closure defined inside `ready()`, which was garbage-collected once `ready()` returned — the signal stopped firing and stale payloads were served with no error surfaced.** `weak=False` makes the registry hold a strong reference so the receiver's lifetime does not depend on where it was defined. This is a fix for an observed failure, not a precaution.

3. **Manual invalidation after `.update()`.** Because `.update()` bypasses signals, every call site using it invalidates explicitly. `shortlinks/api.py` does this after setting `has_variants`, with the reason recorded inline:

   ```python
   ShortLink.objects.filter(id=link.id).update(has_variants=True)
   from .services import invalidate_cache
   invalidate_cache(link.short_code)  # .update() bypasses the post_save signal
   ```

   `record_click()` likewise calls `invalidate_cache(link.short_code)` after its `F()` increment. `invalidate_cache` is a single `cache.delete(cache_key(code))` — delete rather than re-populate, so the next read re-derives from the row and cannot write back a payload built from a stale in-memory instance.

4. **TTL as a backstop.** 3600s bounds the damage from any invalidation that is missed anyway. It is a safety net, not the mechanism.

5. **Expiry and click limits are evaluated on the payload, not the row.** `payload_is_expired()` and `payload_click_limit_reached()` read the cached dict, keeping the hot path free of database access.

## Consequences

**Good:**

- The redirect hot path is one cache read. Postgres is untouched on a hit.
- Destination correctness is immediate for every ORM write — takedown, disable, and expiry propagate on the next request. Given that takedown is Harvest's abuse-response lever, this is the property that matters most.
- New call sites are safe by default. A developer who does not know this cache exists still invalidates it, provided they use `.save()`.
- Invalidate-don't-repopulate keeps the rule simple: there is exactly one place the payload shape is defined (`_payload`).

**Bad / accepted:**

- **`.update()` remains a footgun.** Signals cover instance saves; `.update()` does not fire them, and nothing enforces the manual call. A future `.update()` on `ShortLink` that forgets `invalidate_cache` serves stale payloads for up to an hour with no error. The inline comment at each site is the only guard — there is no test or lint rule asserting this.
- **Click counting and `max_clicks` enforcement are eventually consistent.** `click_count` in a cached payload is a snapshot. Concurrent clicks resolving from cache all read the same count, so a link with `max_clicks` can **overshoot its limit** under concurrency: each request sees the pre-increment value, and the row-level flip to `EXPIRED` in `record_click()` only takes effect for readers after invalidation. The `F()` increment keeps the *stored* count exact — the limit *check* is what lags. This is accepted: `max_clicks` is a soft business control, not a security boundary. Documented rather than fixed, because making it strict would require a database read (or an atomic cache counter) on every redirect, which is the cost this ADR exists to avoid.
- **Bot clicks never invalidate.** `record_click()` returns early for bot user agents before the increment and the invalidation, so unfurl traffic leaves the cached payload untouched — intended (`docs/adr/ADR-0015-shortener-abuse-controls.md`), but it means `click_count` in cache can lag the row for reasons other than the TTL.
- **A shared cache is required in production.** `harvest/settings.py` **refuses to boot** when `DJANGO_PRODUCTION=1` and `CACHE_URL` is unset. Outside production it may fall back to `LocMemCache`, which is **per-process**. Under gunicorn with `--workers 3` (as in `docker-compose.yml`), each LocMem worker holds an independent cache: invalidation in worker 1 does not clear workers 2 and 3, which keep serving a stale — possibly taken-down — destination for up to the full TTL. Celery workers are separate processes again, so `record_click()` running in a worker cannot invalidate the web tier's cache at all. **`CACHE_URL` must point at Redis in any multi-process deployment.** With `LocMemCache`, the invalidation guarantees in this ADR do not hold. This also means Redis is on the redirect path: if Redis is down, resolution falls back to a database read per request (`docs/dr-plan.md` scenario 3).
- Cached payloads survive organization deletion until TTL expiry, since deletion cascades rows without walking short codes (`docs/data-policy.md` → Deletion).
