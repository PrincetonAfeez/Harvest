#!/usr/bin/env python3
"""Concurrent load test for Harvest's core read paths."""

import argparse
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Measure OUR response, not the destination's.

    urllib follows 3xx by default, which on /r/<code>/ would silently time an
    internet round-trip to the customer's destination instead of Harvest's
    redirect latency.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def worker(url, key, n, out, errors):
    for _ in range(n):
        req = urllib.request.Request(url)
        if key:
            req.add_header("Authorization", f"Bearer {key}")
        start = time.perf_counter()
        try:
            with _opener.open(req, timeout=30) as resp:
                resp.read()
                code = resp.status
        except urllib.error.HTTPError as exc:
            exc.read()
            code = exc.code  # 3xx/4xx are real responses we want to time
        except Exception as exc:  # noqa: BLE001
            errors.append(type(exc).__name__)
            continue
        out.append(((time.perf_counter() - start) * 1000, code))


def percentile(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round((pct / 100) * len(ordered) + 0.5)) - 1)
    return ordered[index]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--path", default="/api/v1/url-assets/")
    ap.add_argument("--concurrency", type=int, default=10)
    ap.add_argument("--requests", type=int, default=200)
    ap.add_argument("--slo-p95-ms", type=float, default=300.0)
    args = ap.parse_args()

    key = os.environ.get("HARVEST_API_KEY", "")
    target = args.url.rstrip("/") + args.path
    per = max(1, args.requests // args.concurrency)
    samples, errors = [], []

    print(f"load: {args.concurrency} workers x {per} requests -> {target}")
    started = time.perf_counter()
    threads = [threading.Thread(target=worker, args=(target, key, per, samples, errors)) for _ in range(args.concurrency)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.perf_counter() - started

    latencies = [s[0] for s in samples]
    codes = Counter(s[1] for s in samples)
    total = len(samples)
    if not total:
        print(f"FAIL: no successful samples; errors={Counter(errors)}")
        return 1

    p50, p95, p99 = percentile(latencies, 50), percentile(latencies, 95), percentile(latencies, 99)
    print(f"  requests   : {total} in {elapsed:.2f}s  ({total / elapsed:.1f} req/s)")
    print(f"  status     : {dict(codes)}  errors={len(errors)}")
    print(f"  latency ms : p50={p50:.1f}  p95={p95:.1f}  p99={p99:.1f}  max={max(latencies):.1f}")
    ok = p95 <= args.slo_p95_ms and not errors and set(codes) <= {200, 301, 302, 404, 429}
    print(f"  SLO p95<={args.slo_p95_ms}ms : {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
