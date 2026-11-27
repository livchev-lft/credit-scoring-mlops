"""Smoke-тесты развернутого API (используются CI после деплоя и blue-green скриптом).

    python scripts/deploy/smoke_test.py --url https://staging.credit-scoring.example.ru/api
"""

import argparse
import sys
import time

import httpx

SAMPLE = {
    "LIMIT_BAL": 50000, "SEX": 2, "EDUCATION": 2, "MARRIAGE": 1, "AGE": 35,
    "PAY_0": 2, "PAY_2": 2, "PAY_3": 0, "PAY_4": 0, "PAY_5": 0, "PAY_6": 0,
    "BILL_AMT1": 48000, "BILL_AMT2": 47000, "BILL_AMT3": 46000, "BILL_AMT4": 30000,
    "BILL_AMT5": 29000, "BILL_AMT6": 28000,
    "PAY_AMT1": 0, "PAY_AMT2": 1500, "PAY_AMT3": 1000, "PAY_AMT4": 1000, "PAY_AMT5": 1000, "PAY_AMT6": 800,
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--header", action="append", default=[], help="'Name: value'")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--retries", type=int, default=10)
    args = ap.parse_args()

    headers = dict(h.split(": ", 1) for h in args.header)
    if args.api_key:
        headers["X-API-Key"] = args.api_key
    client = httpx.Client(base_url=args.url.rstrip("/"), headers=headers, timeout=10)
    failures = []

    for _attempt in range(args.retries):
        try:
            if client.get("/health/ready").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(3)
    else:
        sys.exit("API не стал ready")

    def check(name, cond, detail=""):
        print(f"[{'OK' if cond else 'FAIL'}] {name} {detail}")
        if not cond:
            failures.append(name)

    r = client.post("/v1/predict", json={"client_id": "smoke", "features": SAMPLE})
    check("predict 200", r.status_code == 200, r.text[:200])
    if r.status_code == 200:
        body = r.json()
        check("probability in [0,1]", 0 <= body["probability"] <= 1, str(body["probability"]))
        check("decision", body["decision"] in ("approve", "reject"))
    bad = dict(SAMPLE, AGE=500)
    check("validation 422", client.post("/v1/predict", json={"features": bad}).status_code == 422)
    info = client.get("/v1/model")
    check("model info", info.status_code == 200 and info.json()["champion"] is not None)
    lat = []
    for _ in range(20):
        t0 = time.perf_counter()
        client.post("/v1/predict", json={"features": SAMPLE})
        lat.append((time.perf_counter() - t0) * 1000)
    lat.sort()
    check("p95 latency < 300ms (через интернет)", lat[18] < 300, f"{lat[18]:.0f}ms")

    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
