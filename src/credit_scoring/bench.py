"""Утилиты замера производительности инференса."""

import time
from typing import Callable

import numpy as np


def time_fn(fn: Callable[[], object], warmup: int = 20, min_runs: int = 50,
            min_seconds: float = 1.0) -> dict:
    """Замеряет латентность вызова fn(): p50/p95/p99/mean в мс."""
    for _ in range(warmup):
        fn()
    times = []
    started = time.perf_counter()
    while len(times) < min_runs or time.perf_counter() - started < min_seconds:
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1000)
        if len(times) > 200_000:
            break
    arr = np.array(times)
    return {
        "runs": len(arr),
        "mean_ms": round(float(arr.mean()), 4),
        "p50_ms": round(float(np.percentile(arr, 50)), 4),
        "p95_ms": round(float(np.percentile(arr, 95)), 4),
        "p99_ms": round(float(np.percentile(arr, 99)), 4),
    }


def ort_session(path: str, threads: int = 1, providers: list[str] | None = None):
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(path, opts, providers=providers or ["CPUExecutionProvider"])
