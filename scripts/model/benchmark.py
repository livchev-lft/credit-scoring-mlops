"""Нагрузочное тестирование модели на разных конфигурациях CPU/GPU и подбор конфигурации для прода.

Сценарии:
  A. CPU, ONNX Runtime, 1/2/4/8 потоков (≈ размер инстанса в vCPU), батчи 1..4096.
  B. CPU, онлайн-нагрузка: N параллельных «клиентов» (= воркеров uvicorn на поде), batch=1,
     замер пропускной способности (RPS) и хвостовой латентности p99.
  C. GPU (CUDA): PyTorch fp32/fp16 и ONNX Runtime CUDA EP (если установлен onnxruntime-gpu);
     латентность с учётом копирования host<->device, батчи 1..65536.
  D. Рекомендация: стоимость 1 млн предсказаний и число подов под целевую нагрузку.

    python scripts/model/benchmark.py --onnx models/credit_nn.onnx --ckpt models/credit_nn.pt
"""

import argparse
import json
import os
import platform
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from credit_scoring.bench import ort_session, time_fn  # noqa: E402
from credit_scoring.schema import FEATURE_ORDER  # noqa: E402

# Ориентировочные цены Yandex Cloud (₽/час, on-demand, без НДС-нюансов) — ДЛЯ СРАВНЕНИЯ
# КОНФИГУРАЦИЙ МЕЖДУ СОБОЙ. Перед расчётом бюджета сверьте с актуальным прайсом.
PRICE_RUB_PER_HOUR = {
    "cpu-2vcpu-4gb": 2 * 1.20 + 4 * 0.32,
    "cpu-4vcpu-8gb": 4 * 1.20 + 8 * 0.32,
    "cpu-8vcpu-16gb": 8 * 1.20 + 16 * 0.32,
    "gpu-1xT4-4vcpu-16gb": 110.0,
}
TARGET_RPS = 500          # пиковая онлайн-нагрузка скоринга (заявки/сек)
SLO_P99_MS = 50.0         # SLO на латентность модели (без сети)


def cpu_threads_scan(onnx_path: str, x: np.ndarray) -> list[dict]:
    rows = []
    for threads in (1, 2, 4, 8):
        if threads > (os.cpu_count() or 1):
            continue
        sess = ort_session(onnx_path, threads=threads)
        for batch in (1, 64, 1024, 4096):
            xb = x[:batch]
            r = time_fn(lambda s=sess, xb=xb: s.run(None, {"features": xb}), min_seconds=0.5)
            rows.append({"threads": threads, "batch": batch, **r,
                         "rows_per_sec": round(batch / r["mean_ms"] * 1000)})
    return rows


def _worker(args: tuple) -> list[float]:
    onnx_path, x, seed, seconds, barrier = args
    sess = ort_session(onnx_path, threads=1)
    rng = np.random.default_rng(seed)
    for _ in range(200):  # прогрев
        sess.run(None, {"features": x[:1]})
    barrier.wait()
    lat, stop = [], time.perf_counter() + seconds
    while time.perf_counter() < stop:
        i = int(rng.integers(0, len(x)))
        row = x[i:i + 1]
        t0 = time.perf_counter()
        sess.run(None, {"features": row})
        lat.append((time.perf_counter() - t0) * 1000)
    return lat


def concurrency_test(onnx_path: str, x: np.ndarray, workers: int, seconds: float = 3.0) -> dict:
    """N процессов (как N воркеров uvicorn в поде), у каждого своя сессия с 1 intra-op потоком."""
    import multiprocessing as mp

    with mp.Manager() as manager:
        barrier = manager.Barrier(workers)
        with mp.get_context("spawn").Pool(workers) as pool:
            results = pool.map(_worker, [(onnx_path, x[:2000], i, seconds, barrier) for i in range(workers)])
    all_lat = np.concatenate([np.array(v) for v in results])
    return {"workers": workers, "requests": int(all_lat.size), "rps": round(all_lat.size / seconds),
            "p50_ms": round(float(np.percentile(all_lat, 50)), 4),
            "p99_ms": round(float(np.percentile(all_lat, 99)), 4)}


def gpu_scan(onnx_path: str, ckpt: str | None, x: np.ndarray) -> dict:
    out: dict = {"available": False}
    try:
        import torch
    except ImportError:
        return out
    if not torch.cuda.is_available():
        return out
    out.update(available=True, device=torch.cuda.get_device_name(0), torch=[])
    from credit_scoring.model import fuse_for_inference, load_checkpoint

    model = fuse_for_inference(load_checkpoint(ckpt)[0]).cuda().eval()
    big = np.tile(x, (int(np.ceil(65536 / len(x))), 1))[:65536]
    for dtype_name, dtype in (("fp32", torch.float32), ("fp16", torch.float16)):
        m = model.to(dtype)
        for batch in (1, 64, 1024, 4096, 65536):
            xb = big[:batch]

            def run(m=m, xb=xb, dtype=dtype):  # копирование на GPU, инференс, копирование обратно
                with torch.inference_mode():
                    return m(torch.from_numpy(xb).cuda().to(dtype)).float().cpu()

            r = time_fn(run, min_seconds=0.5)
            out["torch"].append({"precision": dtype_name, "batch": batch, **r,
                                 "rows_per_sec": round(batch / r["mean_ms"] * 1000)})
    import onnxruntime as ort

    if "CUDAExecutionProvider" in ort.get_available_providers():
        sess = ort_session(onnx_path, providers=["CUDAExecutionProvider"])
        out["onnx_cuda"] = []
        for batch in (1, 1024, 65536):
            xb = big[:batch]
            r = time_fn(lambda xb=xb: sess.run(None, {"features": xb}), min_seconds=0.5)
            out["onnx_cuda"].append({"batch": batch, **r, "rows_per_sec": round(batch / r["mean_ms"] * 1000)})
    else:
        out["onnx_cuda"] = "onnxruntime-gpu не установлен — замер GPU выполнен через PyTorch CUDA"
    return out


def recommend(conc: list[dict], gpu: dict) -> dict:
    """Подбор конфигурации: сколько подов нужно под TARGET_RPS при соблюдении SLO и сколько это стоит."""
    options = []
    by_workers = {c["workers"]: c for c in conc}
    for name, vcpu in (("cpu-2vcpu-4gb", 2), ("cpu-4vcpu-8gb", 4), ("cpu-8vcpu-16gb", 8)):
        c = by_workers.get(vcpu)
        if not c or c["p99_ms"] > SLO_P99_MS:
            continue
        # 50% запаса: часть CPU уходит на FastAPI/сериализацию/сеть, ориентируемся на половину RPS модели
        effective_rps = c["rps"] * 0.5
        pods = max(2, int(np.ceil(TARGET_RPS / effective_rps)))  # минимум 2 пода для HA
        price = PRICE_RUB_PER_HOUR[name] * pods
        options.append({"config": name, "model_rps_per_pod": c["rps"], "effective_rps_per_pod": effective_rps,
                        "p99_ms": c["p99_ms"], "pods_for_target": pods, "rub_per_hour": round(price, 1),
                        "rub_per_1m_predictions_at_full_load": round(
                            PRICE_RUB_PER_HOUR[name] / (effective_rps * 3600) * 1e6, 3)})
    if gpu.get("available"):
        best = max((r for r in gpu["torch"] if r["precision"] == "fp32"), key=lambda r: r["rows_per_sec"])
        b1 = next(r for r in gpu["torch"] if r["precision"] == "fp32" and r["batch"] == 1)
        options.append({"config": "gpu-1xT4-4vcpu-16gb (замер на " + gpu["device"] + ")",
                        "model_rps_per_pod": round(1000 / b1["mean_ms"]), "batch_rows_per_sec": best["rows_per_sec"],
                        "p99_ms": b1["p99_ms"], "pods_for_target": 2,
                        "rub_per_hour": round(PRICE_RUB_PER_HOUR["gpu-1xT4-4vcpu-16gb"] * 2, 1),
                        "note": "batch=1 упирается в накладные расходы CUDA; GPU выигрывает только в батч-скоринге"})
    cheapest = min((o for o in options if o["config"].startswith("cpu")), key=lambda o: o["rub_per_hour"], default=None)
    return {"target_rps": TARGET_RPS, "slo_p99_ms": SLO_P99_MS, "options": options,
            "recommended": cheapest["config"] if cheapest else None}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--onnx", default="models/credit_nn.onnx")
    ap.add_argument("--ckpt", default="models/credit_nn.pt")
    ap.add_argument("--data", default="data/processed/test.csv")
    ap.add_argument("--report", default="reports/benchmark.json")
    ap.add_argument("--no-gpu", action="store_true")
    args = ap.parse_args()

    x = pd.read_csv(args.data)[FEATURE_ORDER].to_numpy(np.float32)
    x = np.tile(x, (2, 1))
    env = {"platform": platform.platform(), "processor": platform.processor(),
           "cpu_count": os.cpu_count(), "python": platform.python_version()}
    import onnxruntime as ort

    env["onnxruntime"] = ort.__version__
    print("env:", env)

    print("A. CPU threads scan ...")
    cpu = cpu_threads_scan(args.onnx, x)
    print("B. concurrency ...")
    conc = [concurrency_test(args.onnx, x, w) for w in (1, 2, 4, 8) if w <= (os.cpu_count() or 1)]
    for c in conc:
        print(c)
    print("C. GPU ...")
    gpu = {"available": False} if args.no_gpu else gpu_scan(args.onnx, args.ckpt, x)
    rec = recommend(conc, gpu)
    print(json.dumps(rec, indent=2, ensure_ascii=False))

    Path(args.report).write_text(json.dumps({"env": env, "cpu_threads": cpu, "concurrency": conc,
                                             "gpu": gpu, "recommendation": rec}, indent=2, ensure_ascii=False),
                                 encoding="utf-8")


if __name__ == "__main__":
    main()
