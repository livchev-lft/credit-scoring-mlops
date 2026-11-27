"""Locust-сценарий для нагрузочного теста в staging-кластере.

    locust -f scripts/load_test/locustfile.py --host https://staging.credit-scoring.example.ru \
           --users 200 --spawn-rate 20 --run-time 10m --headless --csv reports/locust
"""

import random

import pandas as pd
from locust import HttpUser, between, task

ROWS = (pd.read_csv("data/processed/test.csv")
        .drop(columns=["default.payment.next.month"]).head(5000).to_dict("records"))


class ScoringUser(HttpUser):
    wait_time = between(0.05, 0.2)

    @task(10)
    def predict(self):
        self.client.post("/v1/predict", name="/v1/predict",
                         json={"client_id": f"u{random.randint(0, 10**6)}", "features": random.choice(ROWS)})

    @task(1)
    def predict_batch(self):
        self.client.post("/v1/predict/batch", name="/v1/predict/batch",
                         json={"items": [{"features": r} for r in random.sample(ROWS, 50)]})

    @task(1)
    def health(self):
        self.client.get("/health/ready", name="/health/ready")
