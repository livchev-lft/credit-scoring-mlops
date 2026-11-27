"""Prometheus-метрики приложения (scrape: GET /metrics).

При запуске нескольких воркеров uvicorn используйте PROMETHEUS_MULTIPROC_DIR —
prometheus_client агрегирует метрики всех процессов.
"""

import os

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest, multiprocess

REQUESTS = Counter("http_requests_total", "HTTP-запросы", ["method", "endpoint", "status"])
LATENCY = Histogram("http_request_duration_seconds", "Латентность HTTP-запросов", ["endpoint"],
                    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5))
INFERENCE_LATENCY = Histogram("model_inference_duration_seconds", "Латентность инференса модели",
                              ["model_version"],
                              buckets=(0.00005, 0.0001, 0.00025, 0.0005, 0.001, 0.0025, 0.005, 0.01, 0.05))
PREDICTIONS = Counter("model_predictions_total", "Предсказания", ["model_version", "variant", "decision"])
SCORE = Histogram("model_prediction_score", "Распределение вероятности дефолта", ["model_version"],
                  buckets=tuple(i / 20 for i in range(1, 21)))
FEATURE_VALUE = Histogram("model_input_feature_value", "Распределение ключевых входных признаков",
                          ["feature"], buckets=(-2, -1, 0, 1, 2, 3, 5, 10, 25, 50, 100, 1e3, 1e4, 1e5, 1e6))
VALIDATION_ERRORS = Counter("model_input_validation_errors_total", "Невалидные входные данные")
CACHE = Counter("prediction_cache_total", "Обращения к кешу", ["result"])
SHADOW_DISAGREEMENT = Counter("shadow_decision_disagreement_total",
                              "Расхождение решений champion vs challenger в shadow-режиме")
SHADOW_SCORE_DIFF = Histogram("shadow_score_abs_diff", "|p_champion - p_challenger| в shadow-режиме",
                              buckets=(0.001, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5))
MODEL_INFO = Gauge("model_info", "Загруженные модели", ["role", "model_version", "sha256"],
                   multiprocess_mode="liveall")

MONITORED_FEATURES = ("LIMIT_BAL", "AGE", "PAY_0", "BILL_AMT1", "PAY_AMT1")


def render() -> tuple[bytes, str]:
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return generate_latest(registry), CONTENT_TYPE_LATEST
    return generate_latest(), CONTENT_TYPE_LATEST
