import numpy as np
import pandas as pd

from credit_scoring.data import apply_synthetic_drift
from credit_scoring.drift import data_drift, prediction_drift, psi
from credit_scoring.schema import FEATURE_ORDER


def _frame(n: int, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({f: rng.normal(50_000, 20_000, n) for f in FEATURE_ORDER})
    for c in ["SEX"]:
        df[c] = rng.integers(1, 3, n)
    for c in ["EDUCATION"]:
        df[c] = rng.integers(1, 5, n)
    for c in ["MARRIAGE"]:
        df[c] = rng.integers(1, 4, n)
    for c in ["PAY_0", "PAY_2", "PAY_3", "PAY_4", "PAY_5", "PAY_6"]:
        df[c] = rng.integers(-2, 3, n)
    df["AGE"] = rng.integers(21, 70, n)
    df["default.payment.next.month"] = rng.integers(0, 2, n)
    return df


def test_no_drift_on_same_distribution():
    res = data_drift(_frame(3000, 1), _frame(3000, 2))
    assert res["drift_share"] < 0.1
    assert not res["dataset_drift"]


def test_drift_detected_after_shift():
    ref = _frame(3000, 1)
    cur = apply_synthetic_drift(_frame(3000, 2), strength=0.6)
    res = data_drift(ref, cur)
    assert res["dataset_drift"]
    drifted = {f["feature"] for f in res["features"] if f["drifted"]}
    assert {"BILL_AMT1", "LIMIT_BAL"} <= drifted


def test_small_sample_uses_statistical_tests():
    res = data_drift(_frame(3000, 1), _frame(300, 2))
    methods = {f["method"] for f in res["features"]}
    assert methods == {"ks", "chi2"}


def test_psi_properties():
    rng = np.random.default_rng(0)
    a = rng.beta(2, 5, 5000)
    assert psi(a, a) < 1e-6
    assert psi(a, rng.beta(5, 2, 5000)) > 0.25
    assert prediction_drift(a, rng.beta(2, 5, 5000))["drifted"] is False
