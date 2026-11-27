"""Обучение NN-модели кредитного скоринга.

Стадия `train` в dvc.yaml; тот же скрипт запускается Airflow-DAG'ом переобучения
в KubernetesPodOperator (образ credit-scoring-trainer).

Выход:
  models/credit_nn.pt          — чекпойнт PyTorch (веса + архитектура + порог)
  reports/train_metrics.json   — метрики на test
Если задан MLFLOW_TRACKING_URI и установлен mlflow — параметры/метрики/артефакт логируются в MLflow.
"""

import argparse
import json
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import yaml
from sklearn.metrics import f1_score, precision_score, recall_score, roc_auc_score
from torch import nn
from torch.utils.data import DataLoader, TensorDataset

from credit_scoring.model import CreditScoringNet, save_checkpoint
from credit_scoring.schema import FEATURE_ORDER, TARGET_COLUMN


def set_seed(seed: int) -> None:
    np.random.seed(seed)
    torch.manual_seed(seed)


def xy(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    return df[FEATURE_ORDER].to_numpy(np.float32), df[TARGET_COLUMN].to_numpy(np.float32)


@torch.no_grad()
def predict_proba(model: nn.Module, x: np.ndarray) -> np.ndarray:
    model.eval()
    return model(torch.from_numpy(x)).numpy()


def best_threshold(y: np.ndarray, p: np.ndarray) -> float:
    grid = np.linspace(0.1, 0.9, 81)
    scores = [f1_score(y, p >= t) for t in grid]
    return float(grid[int(np.argmax(scores))])


def classification_metrics(y: np.ndarray, p: np.ndarray, threshold: float) -> dict:
    pred = (p >= threshold).astype(int)
    return {
        "roc_auc": round(float(roc_auc_score(y, p)), 4),
        "f1": round(float(f1_score(y, pred)), 4),
        "precision": round(float(precision_score(y, pred, zero_division=0)), 4),
        "recall": round(float(recall_score(y, pred)), 4),
        "threshold": round(threshold, 3),
    }


def fit(model: CreditScoringNet, x_tr, y_tr, x_val, y_val, params: dict, log=print) -> CreditScoringNet:
    """Цикл обучения с early stopping по ROC-AUC на валидации. Используется и в pruning fine-tune."""
    pos_weight = torch.tensor((1 - y_tr.mean()) / y_tr.mean())
    loss_fn = nn.BCEWithLogitsLoss(pos_weight=pos_weight)
    opt = torch.optim.AdamW(model.parameters(), lr=params["lr"], weight_decay=params["weight_decay"])
    sched = torch.optim.lr_scheduler.ReduceLROnPlateau(opt, mode="max", factor=0.5, patience=3)
    loader = DataLoader(TensorDataset(torch.from_numpy(x_tr), torch.from_numpy(y_tr)),
                        batch_size=params["batch_size"], shuffle=True, drop_last=True)

    best_auc, best_state, bad = -1.0, None, 0
    for epoch in range(1, params["epochs"] + 1):
        model.train()
        total = 0.0
        for xb, yb in loader:
            opt.zero_grad()
            loss = loss_fn(model.logits(xb), yb)
            loss.backward()
            opt.step()
            total += loss.item() * len(xb)
        auc = roc_auc_score(y_val, predict_proba(model, x_val))
        sched.step(auc)
        log(f"epoch {epoch:3d}  loss={total / len(loader.dataset):.4f}  val_auc={auc:.4f}")
        if auc > best_auc + 1e-4:
            best_auc, bad = auc, 0
            best_state = {k: v.detach().clone() for k, v in model.state_dict().items()}
        else:
            bad += 1
            if bad >= params["patience"]:
                log(f"early stopping (best val_auc={best_auc:.4f})")
                break
    model.load_state_dict(best_state)
    model.eval()
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description="Обучение NN кредитного скоринга")
    parser.add_argument("--params", default="params.yaml")
    parser.add_argument("--data", default="data/processed")
    parser.add_argument("--out", default="models/credit_nn.pt")
    parser.add_argument("--metrics", default="reports/train_metrics.json")
    args = parser.parse_args()

    params = yaml.safe_load(Path(args.params).read_text(encoding="utf-8"))["train"]
    set_seed(params["seed"])
    torch.set_num_threads(min(8, os.cpu_count() or 1))

    data = Path(args.data)
    x_tr, y_tr = xy(pd.read_csv(data / "train.csv"))
    x_val, y_val = xy(pd.read_csv(data / "val.csv"))
    x_te, y_te = xy(pd.read_csv(data / "test.csv"))

    model = CreditScoringNet(hidden=params["hidden"], dropout=params["dropout"])
    model.preprocess.fit(x_tr)

    started = time.time()
    model = fit(model, x_tr, y_tr, x_val, y_val, params)
    train_seconds = round(time.time() - started, 1)

    threshold = best_threshold(y_val, predict_proba(model, x_val))
    metrics = classification_metrics(y_te, predict_proba(model, x_te), threshold)
    metrics.update({
        "train_seconds": train_seconds,
        "n_params": int(sum(p.numel() for p in model.parameters())),
        "train_rows": int(len(x_tr)),
    })

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.metrics).parent.mkdir(parents=True, exist_ok=True)
    save_checkpoint(model, args.out, extra={"threshold": threshold, "metrics": metrics,
                                            "feature_order": FEATURE_ORDER})
    Path(args.metrics).write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print(json.dumps(metrics, indent=2))

    _log_mlflow(params, metrics, args.out)


def _log_mlflow(params: dict, metrics: dict, artifact: str) -> None:
    if not os.environ.get("MLFLOW_TRACKING_URI"):
        return
    try:
        import mlflow
    except ImportError:
        print("MLFLOW_TRACKING_URI задан, но mlflow не установлен — пропускаю логирование")
        return
    mlflow.set_experiment(os.environ.get("MLFLOW_EXPERIMENT", "credit-scoring-nn"))
    with mlflow.start_run(run_name=os.environ.get("MLFLOW_RUN_NAME")):
        mlflow.log_params({k: str(v) for k, v in params.items()})
        mlflow.log_metrics({k: v for k, v in metrics.items() if isinstance(v, (int, float))})
        mlflow.log_artifact(artifact)


if __name__ == "__main__":
    main()
