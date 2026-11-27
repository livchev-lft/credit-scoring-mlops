"""Кеш предсказаний в Redis (ключ = версия модели + хэш вектора признаков).

Повторные запросы по одной и той же анкете (частый случай: перезапросы фронта, ретраи
интеграций) отдаются из кеша. Если Redis недоступен — сервис продолжает работать без кеша
(деградация, а не отказ).
"""

import hashlib
import json
import logging

import numpy as np

log = logging.getLogger("api.cache")


class PredictionCache:
    def __init__(self, url: str, ttl: int):
        self.ttl = ttl
        self.client = None
        if url:
            try:
                import redis

                self.client = redis.Redis.from_url(url, socket_timeout=0.05, socket_connect_timeout=0.2)
                self.client.ping()
                log.info("redis cache enabled", extra={"redis_url": url.split("@")[-1]})
            except Exception as exc:  # noqa: BLE001
                log.warning("redis unavailable, cache disabled", extra={"error": str(exc)})
                self.client = None

    @property
    def enabled(self) -> bool:
        return self.client is not None

    @staticmethod
    def key(version: str, vector: np.ndarray) -> str:
        return f"pred:{version}:{hashlib.sha1(vector.astype(np.float32).tobytes()).hexdigest()}"

    def get(self, key: str) -> dict | None:
        if not self.client:
            return None
        try:
            raw = self.client.get(key)
            return json.loads(raw) if raw else None
        except Exception:  # noqa: BLE001
            return None

    def set(self, key: str, value: dict) -> None:
        if not self.client:
            return
        try:
            self.client.setex(key, self.ttl, json.dumps(value))
        except Exception:  # noqa: BLE001
            pass
