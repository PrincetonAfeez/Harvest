# Capacity & Load Testing

Evidence for the performance targets in `Harvest.md` §24 (dashboard/API list p95 < 300 ms).
Tool: `ops/scripts/loadtest.py` (stdlib only, no external load generator required).

```bash
HARVEST_API_KEY=hvst_... python ops/scripts/loadtest.py \
  --url http://localhost:8000 --path /api/v1/url-assets/ --concurrency 20 --requests 600
```

## Test environment (read this before trusting the numbers)

| Property | Value |
|---|---|
| Host | Developer laptop, Docker Desktop on Windows (WSL2 VM) |
| Web | 1 container, gunicorn `gthread`, 3 workers × 8 threads |
| DB / cache | `postgres:17` and `redis:7` containers on the same host |
| Dataset | Seeded demo data (single org, single asset) |

**This is not a production-representative rig.** A laptop VM sharing CPU with the
database, broker, and load generator establishes a floor well above what dedicated
infrastructure would show. Treat these as *relative* signals and a saturation
datapoint, not as production SLO validation. Re-run against staging on real
infrastructure before making an availability commitment to a customer.

## Results (2026-07-16)

| Scenario | Concurrency | Throughput | p50 | p95 | Verdict |
|---|---|---|---|---|---|
| `/r/<code>/` public redirect | 1 | 26 req/s | **40 ms** | 69 ms | PASS |
| `/r/<code>/` public redirect | 20 | 85 req/s | 190 ms | **518 ms** | Saturated (see below) |
| `/ops/healthz/` trivial view | 20 | 154 req/s | 114 ms | 222 ms | Container floor |
| `/api/v1/url-assets/` | 20 | 199 req/s | 60 ms | 156 ms | Throttled (429s) — see below |

### Interpretation

- **The redirect path itself is fast.** At concurrency 1 it serves in 40 ms p50 —
  cache-first resolution plus an asynchronous click enqueue, as designed. The
  endpoint is not the bottleneck.
- **The p95 at concurrency 20 is queueing, not slow code.** A trivial JSON view
  (`/healthz`) already costs 114 ms p50 at the same concurrency on this rig, so the
  container is saturated before application logic matters. The lever is horizontal
  (more web replicas/workers), not code.
- **Measured saturation point: ~85 req/s** for the redirect surface at this sizing.
  Size production from expected redirect QPS with headroom, and load-test again there.
- **Rate limiting works as designed.** An unmodified run of `/api/v1/url-assets/` at
  200 req/s returned `429` for 337/400 requests — the per-org throttle (600/min)
  correctly shed the excess. The row above was taken with the throttle raised, so it
  measures serving cost, not throttle behaviour.

## Methodology notes (learned the hard way)

- **Do not follow redirects when timing a redirect.** `urllib` follows `3xx` by
  default; an early run reported ~300 ms p50 for `/r/<code>/` because it was timing an
  internet round-trip to `example.com`, not Harvest. `loadtest.py` installs a
  no-redirect opener and asserts the response is a `302`. If a redirect benchmark
  reports `200`, it is measuring the wrong thing.
- **Throttle state persists between runs.** The per-org counter lives in Redis with a
  60 s window; back-to-back runs inherit the previous run's budget. Either wait out the
  window or raise `API_ORG_THROTTLE` for the measurement.
- **Establish a baseline.** Always measure a trivial endpoint at the same concurrency.
  Without the `/healthz` baseline the redirect result reads as an application defect
  rather than container saturation.

## Not yet tested

- Sustained/soak load (memory growth, connection leaks over hours).
- Worker throughput under a real crawl/monitor fleet.
- Large-dataset queries (all results are single-tenant, single-asset).
- Production infrastructure of any kind.
