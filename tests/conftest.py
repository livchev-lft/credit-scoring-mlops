import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
os.chdir(ROOT)

SAMPLE = {
    "LIMIT_BAL": 50000, "SEX": 2, "EDUCATION": 2, "MARRIAGE": 1, "AGE": 35,
    "PAY_0": 2, "PAY_2": 2, "PAY_3": 0, "PAY_4": 0, "PAY_5": 0, "PAY_6": 0,
    "BILL_AMT1": 48000, "BILL_AMT2": 47000, "BILL_AMT3": 46000, "BILL_AMT4": 30000,
    "BILL_AMT5": 29000, "BILL_AMT6": 28000,
    "PAY_AMT1": 0, "PAY_AMT2": 1500, "PAY_AMT3": 1000, "PAY_AMT4": 1000, "PAY_AMT5": 1000, "PAY_AMT6": 800,
}


@pytest.fixture
def sample():
    return dict(SAMPLE)


def make_client(monkeypatch, **env):
    """Клиент FastAPI с заданным окружением (Settings читается при импорте — перезагружаем модули)."""
    import importlib

    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    import api.app
    import api.config

    importlib.reload(api.config)
    importlib.reload(api.app)
    from fastapi.testclient import TestClient

    return TestClient(api.app.app)
