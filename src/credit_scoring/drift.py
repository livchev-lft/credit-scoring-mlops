"""Статистика дрифта: data drift по признакам, prediction drift (PSI), concept drift (деградация качества).

Методы повторяют дефолты Evidently, чтобы цифры совпадали с его HTML-отчётом:
  - числовые признаки: KS-тест (p < 0.05) при n <= 1000, иначе нормированная Wasserstein-дистанция (> 0.1);
  - категориальные: chi^2 (p < 0.05) при n <= 1000, иначе PSI (> 0.1).
Score всегда «чем больше, тем сильнее дрифт» (для p-value публикуется 1 - p).
"""

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd
from scipy import stats

from credit_scoring.schema import CATEGORICAL_FEATURES, FEATURE_ORDER

PSI_THRESHOLD = 0.1
WASSERSTEIN_THRESHOLD = 0.1
P_VALUE = 0.05


@dataclass
class FeatureDrift:
    feature: str
    kind: str
    method: str
    score: float
    threshold: float
    drifted: bool
    ref_mean: float
    cur_mean: float


def psi(ref: np.ndarray, cur: np.ndarray, bins: int = 10, categorical: bool = False) -> float:
    """Population Stability Index."""
    if categorical:
        cats = np.union1d(np.unique(ref), np.unique(cur))
        r = np.array([(ref == c).mean() for c in cats])
        c = np.array([(cur == c).mean() for c in cats])
    else:
        edges = np.unique(np.quantile(ref, np.linspace(0, 1, bins + 1)))
        if len(edges) < 3:
            return 0.0
        edges[0], edges[-1] = -np.inf, np.inf
        r = np.histogram(ref, edges)[0] / len(ref)
        c = np.histogram(cur, edges)[0] / len(cur)
    r, c = np.clip(r, 1e-6, None), np.clip(c, 1e-6, None)
    return float(np.sum((c - r) * np.log(c / r)))


def feature_drift(ref: pd.Series, cur: pd.Series, categorical: bool) -> FeatureDrift:
    r, c = ref.dropna().to_numpy(), cur.dropna().to_numpy()
    small = len(c) <= 1000
    if categorical:
        if small:
            cats = np.union1d(np.unique(r), np.unique(c))
            obs = np.array([(c == k).sum() for k in cats]) + 0.5
            exp = np.array([(r == k).mean() for k in cats]) * len(c) + 0.5
            p = stats.chisquare(obs, exp * obs.sum() / exp.sum()).pvalue
            method, score, thr, drifted = "chi2", 1 - p, 1 - P_VALUE, p < P_VALUE
        else:
            score = psi(r, c, categorical=True)
            method, thr, drifted = "psi", PSI_THRESHOLD, score > PSI_THRESHOLD
    else:
        if small:
            p = stats.ks_2samp(r, c).pvalue
            method, score, thr, drifted = "ks", 1 - p, 1 - P_VALUE, p < P_VALUE
        else:
            norm = np.std(r) or 1.0
            score = stats.wasserstein_distance(r, c) / norm
            method, thr, drifted = "wasserstein_norm", WASSERSTEIN_THRESHOLD, score > WASSERSTEIN_THRESHOLD
    return FeatureDrift(ref.name, "categorical" if categorical else "numerical", method, round(float(score), 4),
                        thr, bool(drifted), round(float(np.mean(r)), 3), round(float(np.mean(c)), 3))


def data_drift(reference: pd.DataFrame, current: pd.DataFrame, drift_share_threshold: float = 0.3) -> dict:
    rows = [feature_drift(reference[f], current[f], f in CATEGORICAL_FEATURES) for f in FEATURE_ORDER]
    share = sum(r.drifted for r in rows) / len(rows)
    return {
        "n_reference": len(reference), "n_current": len(current),
        "drift_share": round(share, 4), "n_drifted": sum(r.drifted for r in rows),
        "dataset_drift": share > drift_share_threshold,
        "features": [asdict(r) for r in rows],
    }


def prediction_drift(p_ref: np.ndarray, p_cur: np.ndarray) -> dict:
    score = psi(p_ref, p_cur, bins=10)
    return {"psi": round(score, 4), "drifted": score > PSI_THRESHOLD,
            "ref_mean": round(float(p_ref.mean()), 4), "cur_mean": round(float(p_cur.mean()), 4)}


def performance(y: np.ndarray, p: np.ndarray, threshold: float) -> dict:
    from sklearn.metrics import f1_score, precision_score, recall_score, roc_auc_score

    pred = p >= threshold
    return {"roc_auc": round(float(roc_auc_score(y, p)), 4), "f1": round(float(f1_score(y, pred)), 4),
            "precision": round(float(precision_score(y, pred, zero_division=0)), 4),
            "recall": round(float(recall_score(y, pred)), 4), "default_rate": round(float(y.mean()), 4),
            "n": int(len(y))}
