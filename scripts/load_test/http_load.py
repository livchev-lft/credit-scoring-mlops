"""HTTP-нагрузочный тест API (end-to-end: сеть + FastAPI + валидация + ONNX).

    python scripts/load_test/http_load.py --url http://localhost:8000 --concurrency 1 8 32 64 --seconds 10

Для длительных/распределённых тестов используйте locust: scripts/load_test/locustfile.py
"""

import argparse
import asyncio
import json
import time
from pathlib import Path

import httpx
import numpy as np
import pandas as pd


async def run_level(url: str, rows: list[dict], concurrency: int, seconds: float) -> dict:
    lat, errors = [], 0
    stop = time.perf_counter() + seconds
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(base_url=url, limits=limits, timeout=10) as client:
        async def user(uid: int) -> None:
            nonlocal errors
            i = uid
            while time.perf_counter() < stop:
                payload = {"client_id": f"load-{uid}-{i}", "features": rows[i % len(rows)]}
                t0 = time.perf_counter()
                try:
                    r = await client.post("/v1/predict", json=payload)
                    if r.status_code != 200:
                        errors += 1
                except httpx.HTTPError:
                    errors += 1
                lat.append((time.perf_counter() - t0) * 1000)
                i += concurrency

        await asyncio.gather(*(user(u) for u in range(concurrency)))
    return {"latencies": lat, "errors": errors}


def _proc(args: tuple) -> dict:
    url, rows, concurrency, seconds = args
    return asyncio.run(run_level(url, rows, concurrency, seconds))


def run_multi(url: str, rows: list[dict], concurrency: int, seconds: float, procs: int) -> dict:
    """Генератор нагрузки в нескольких процессах: один asyncio-процесс httpx упирается в ~300-500 RPS
    и сам становится узким местом, искажая результат."""
    import multiprocessing as mp

    procs = max(1, min(procs, concurrency))
    per = [concurrency // procs + (1 if i < concurrency % procs else 0) for i in range(procs)]
    with mp.get_context("spawn").Pool(procs) as pool:
        parts = pool.map(_proc, [(url, rows, c, seconds) for c in per])
    arr = np.concatenate([np.array(p["latencies"]) for p in parts])
    return {"concurrency": concurrency, "client_procs": procs, "requests": int(arr.size),
            "errors": sum(p["errors"] for p in parts), "rps": round(arr.size / seconds, 1),
            "p50_ms": round(float(np.percentile(arr, 50)), 2), "p95_ms": round(float(np.percentile(arr, 95)), 2),
            "p99_ms": round(float(np.percentile(arr, 99)), 2)}


async def main_async(args) -> None:
    df = pd.read_csv(args.data).drop(columns=["default.payment.next.month"], errors="ignore")
    rows = [{k: float(v) for k, v in r.items()} for r in df.head(2000).to_dict("records")]
    results = []
    for c in args.concurrency:
        res = run_multi(args.url, rows, c, args.seconds, args.procs)
        res["label"] = args.label
        print(res)
        results.append(res)
    out = Path(args.report)
    existing = json.loads(out.read_text(encoding="utf-8")) if out.exists() and args.append else []
    out.write_text(json.dumps(existing + results, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--data", default="data/processed/test.csv")
    ap.add_argument("--concurrency", type=int, nargs="+", default=[1, 8, 32, 64])
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--label", default="api")
    ap.add_argument("--report", default="reports/http_load.json")
    ap.add_argument("--append", action="store_true")
    ap.add_argument("--procs", type=int, default=4, help="процессов-генераторов нагрузки")
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
