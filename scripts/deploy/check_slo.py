"""Проверка SLO после релиза по метрикам Prometheus. Код возврата 1 => откат.

    python scripts/deploy/check_slo.py --namespace credit-scoring-production --minutes 10

Prometheus берётся из PROMETHEUS_URL (в CI — через kubectl port-forward).
"""

import argparse
import os
import sys
import time

import httpx

QUERIES = {
    "error_rate": ('sum(rate(http_requests_total{{namespace="{ns}",status=~"5..",{sel}}}[2m]))'
                   ' / sum(rate(http_requests_total{{namespace="{ns}",{sel}}}[2m]))', 0.01),
    "latency_p95_s": ('histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket'
                      '{{namespace="{ns}",endpoint="/v1/predict",{sel}}}[2m])))', 0.1),
}


def query(url: str, q: str) -> float | None:
    r = httpx.get(f"{url}/api/v1/query", params={"query": q}, timeout=10)
    r.raise_for_status()
    res = r.json()["data"]["result"]
    if not res:
        return None
    v = float(res[0]["value"][1])
    return None if v != v else v  # NaN -> None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--namespace", required=True)
    ap.add_argument("--minutes", type=int, default=5)
    ap.add_argument("--color", default=None)
    ap.add_argument("--prometheus", default=os.environ.get("PROMETHEUS_URL", "http://localhost:9090"))
    args = ap.parse_args()

    sel = f'pod=~"credit-scoring-api-{args.color}-.*"' if args.color else 'pod=~"credit-scoring-api-.*"'
    deadline = time.time() + args.minutes * 60
    while time.time() < deadline:
        for name, (tpl, limit) in QUERIES.items():
            v = query(args.prometheus, tpl.format(ns=args.namespace, sel=sel))
            print(f"{name}={v} (limit {limit})")
            if v is not None and v > limit:
                print(f"SLO нарушен: {name}={v:.4f} > {limit}")
                sys.exit(1)
        time.sleep(30)
    print("SLO соблюдён")


if __name__ == "__main__":
    main()
