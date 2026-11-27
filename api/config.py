"""Конфигурация сервиса из переменных окружения (в K8s — ConfigMap + Secret)."""

import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    model_dir: str = field(default_factory=lambda: os.environ.get("MODEL_DIR", "models"))
    # champion — основная модель; challenger — кандидат для A/B или shadow
    champion_model: str = field(default_factory=lambda: os.environ.get("CHAMPION_MODEL", "credit_nn.onnx"))
    champion_version: str = field(default_factory=lambda: os.environ.get("CHAMPION_VERSION", "v2.0-nn"))
    challenger_model: str = field(default_factory=lambda: os.environ.get("CHALLENGER_MODEL", ""))
    challenger_version: str = field(default_factory=lambda: os.environ.get("CHALLENGER_VERSION", "v2.1-nn-pruned"))
    # Режим challenger: "off" | "ab" (часть трафика получает ответ challenger) | "shadow" (только логируется)
    challenger_mode: str = field(default_factory=lambda: os.environ.get("CHALLENGER_MODE", "off"))
    ab_weight: float = field(default_factory=lambda: float(os.environ.get("AB_WEIGHT", "0.1")))

    redis_url: str = field(default_factory=lambda: os.environ.get("REDIS_URL", ""))
    cache_ttl_seconds: int = field(default_factory=lambda: int(os.environ.get("CACHE_TTL_SECONDS", "300")))

    api_key: str = field(default_factory=lambda: os.environ.get("API_KEY", ""))  # из Secret; пусто = без auth
    log_level: str = field(default_factory=lambda: os.environ.get("LOG_LEVEL", "INFO"))
    log_features: bool = field(default_factory=lambda: _bool("LOG_FEATURES", True))  # для мониторинга дрифта
    environment: str = field(default_factory=lambda: os.environ.get("ENVIRONMENT", "local"))
    ort_threads: int = field(default_factory=lambda: int(os.environ.get("ORT_THREADS", "1")))
    max_batch: int = field(default_factory=lambda: int(os.environ.get("MAX_BATCH", "1000")))


settings = Settings()
