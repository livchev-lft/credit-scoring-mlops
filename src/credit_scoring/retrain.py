"""Пайплайн переобучения (запускается Airflow в KubernetesPodOperator, образ credit-scoring-trainer).

    python -m credit_scoring.retrain train   [--new-data s3://bucket/labeled/2026-11.csv] [--no-dvc]
    python -m credit_scoring.retrain publish --version v2.3-nn-20261126

train:
  1. (DVC) подтягивает текущие данные и модель-чемпион из remote
  2. дописывает новые размеченные заявки к сырым данным (если переданы)
  3. dvc repro: prepare -> train -> export_onnx -> validate_onnx -> prune -> quantize
  4. сравнивает challenger vs champion на ОДНОЙ и той же свежей отложенной выборке
  5. quality gates: AUC >= min_auc, падение AUC к чемпиону <= max_auc_drop, ONNX-валидация пройдена
  6. dvc push артефактов, логирование в MLflow, метрики в Pushgateway
  7. пишет /airflow/xcom/return.json -> Airflow (model_version, метрики, approved)

publish (только если approved):
  ветка retrain/<version> с обновлёнными dvc.lock/params -> Pull Request (GitHub API).
  Дальше — обычный путь кода: CI-гейты -> review -> merge -> staging (shadow) -> production canary.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yaml
from sklearn.metrics import roc_auc_score

from credit_scoring.schema import FEATURE_ORDER, TARGET_COLUMN

RAW = Path("data/raw/UCI_Credit_Card.csv")
CHAMPION_DIR = Path(tempfile.gettempdir()) / "credit_scoring_champion"
XCOM = Path(os.environ.get("XCOM_PATH", "/airflow/xcom/return.json"))
STAGES = [
    [sys.executable, "-m", "credit_scoring.data"],
    [sys.executable, "-m", "credit_scoring.train"],
    [sys.executable, "scripts/model/onnx_conversion.py", "--export-unfused", "models/credit_nn_unfused.onnx", "--skip-bench"],
    [sys.executable, "scripts/model/validate_onnx.py", "--onnx", "models/credit_nn.onnx", "--ckpt", "models/credit_nn.pt"],
    [sys.executable, "scripts/model/prune.py"],
    [sys.executable, "scripts/model/quantize_onnx.py"],
]


def sh(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    print("$", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=check)


def evaluate_onnx(path: Path, df: pd.DataFrame) -> float:
    import onnxruntime as ort

    sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    p = sess.run(None, {sess.get_inputs()[0].name: df[FEATURE_ORDER].to_numpy(np.float32)})[0].reshape(-1)
    return float(roc_auc_score(df[TARGET_COLUMN], p))


def append_new_data(uri: str) -> int:
    """Дописывает новые размеченные заявки к сырым данным (дедупликация по всем полям)."""
    sys.path.insert(0, str(Path("scripts/monitoring").resolve()))
    from drift_monitor import read_any

    new = read_any(uri)
    raw = pd.read_csv(RAW)
    if "ID" in raw.columns and "ID" not in new.columns:
        new.insert(0, "ID", np.arange(raw["ID"].max() + 1, raw["ID"].max() + 1 + len(new)))
    merged = pd.concat([raw, new[raw.columns]], ignore_index=True).drop_duplicates(subset=FEATURE_ORDER + [TARGET_COLUMN])
    merged.to_csv(RAW, index=False)
    return len(merged) - len(raw)


def push_metrics(duration: float, result: dict) -> None:
    gw = os.environ.get("PUSHGATEWAY_URL")
    if not gw:
        return
    from prometheus_client import CollectorRegistry, Gauge, push_to_gateway

    reg = CollectorRegistry()
    Gauge("credit_scoring_retrain_duration_seconds", "", registry=reg).set(duration)
    Gauge("credit_scoring_retrain_candidate_auc", "", registry=reg).set(result["candidate_auc"])
    Gauge("credit_scoring_retrain_approved", "", registry=reg).set(int(result["approved"]))
    if result["approved"]:
        Gauge("credit_scoring_retrain_last_success_timestamp_seconds", "", registry=reg).set_to_current_time()
    push_to_gateway(gw, job="retrain", registry=reg)


def log_mlflow(result: dict) -> None:
    if not os.environ.get("MLFLOW_TRACKING_URI"):
        return
    try:
        import mlflow
    except ImportError:
        return
    mlflow.set_experiment("credit-scoring-retraining")
    with mlflow.start_run(run_name=result["model_version"]):
        mlflow.log_metrics({k: v for k, v in result.items() if isinstance(v, (int, float)) and not isinstance(v, bool)})
        mlflow.set_tags({"approved": str(result["approved"]), "reason": result.get("trigger", "")})
        for f in ("models/credit_nn.onnx", "models/credit_nn.meta.json", "reports/onnx_validation.json"):
            if Path(f).exists():
                mlflow.log_artifact(f)


def cmd_train(args) -> None:
    started = time.time()
    use_dvc = not args.no_dvc and shutil.which("dvc") is not None
    params = yaml.safe_load(Path("params.yaml").read_text(encoding="utf-8"))["validate"]

    if use_dvc:
        sh(["dvc", "pull", "--force"])
    # Сохраняем чемпиона до переобучения
    CHAMPION_DIR.mkdir(parents=True, exist_ok=True)
    champion = Path("models/credit_nn.onnx")
    has_champion = champion.exists()
    if has_champion:
        shutil.copy(champion, CHAMPION_DIR / "credit_nn.onnx")

    added = append_new_data(args.new_data) if args.new_data else 0
    if added and use_dvc:
        sh(["dvc", "add", str(RAW)])
    print(f"новых заявок добавлено: {added}")

    if use_dvc:
        sh(["dvc", "repro"])
    else:
        for stage in STAGES:
            sh(stage)

    holdout = pd.read_csv("data/processed/test.csv")
    cand_auc = evaluate_onnx(Path("models/credit_nn.onnx"), holdout)
    champ_auc = evaluate_onnx(CHAMPION_DIR / "credit_nn.onnx", holdout) if has_champion else None
    validation = json.loads(Path("reports/onnx_validation.json").read_text(encoding="utf-8"))

    gates = {
        "onnx_validation_passed": bool(validation.get("passed")),
        "auc_above_floor": cand_auc >= params["min_auc"],
        "not_worse_than_champion": champ_auc is None or cand_auc >= champ_auc - params["max_auc_drop"],
    }
    version = args.version or f"v2.{datetime.now(timezone.utc):%Y%m%d%H%M}-nn"
    result = {
        "model_version": version, "trigger": args.trigger, "new_rows": added,
        "candidate_auc": round(cand_auc, 4), "champion_auc": round(champ_auc, 4) if champ_auc else None,
        "gates": gates, "approved": all(gates.values()),
        "duration_seconds": round(time.time() - started, 1),
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))

    if result["approved"] and use_dvc and not args.skip_push:
        sh(["dvc", "push"])
    log_mlflow(result)
    push_metrics(time.time() - started, result)
    try:
        XCOM.parent.mkdir(parents=True, exist_ok=True)
        XCOM.write_text(json.dumps(result), encoding="utf-8")
    except OSError:
        Path("reports/retrain_result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")


def cmd_publish(args) -> None:
    """Ветка с новым dvc.lock + PR. Требует GITHUB_TOKEN (fine-grained: contents+pull_requests write)."""
    import httpx

    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    branch = f"retrain/{args.version}"
    sh(["git", "checkout", "-B", branch])
    sh(["git", "add", "dvc.lock", "data/raw/UCI_Credit_Card.csv.dvc", "params.yaml"])
    sh(["git", "-c", "user.name=retrain-bot", "-c", "user.email=retrain-bot@users.noreply.github.com",
        "commit", "-m", f"model: retrain {args.version}\n\n{args.summary}"])
    sh(["git", "push", f"https://x-access-token:{token}@github.com/{repo}.git", f"HEAD:{branch}", "--force"])
    r = httpx.post(f"https://api.github.com/repos/{repo}/pulls", timeout=30,
                   headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                   json={"title": f"Model retrain {args.version}", "head": branch, "base": "main",
                         "body": f"Автоматическое переобучение (Airflow).\n\n```json\n{args.summary}\n```\n\n"
                                 "После merge: staging (shadow) -> production canary с авто-rollback."})
    r.raise_for_status()
    print("PR:", r.json()["html_url"])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("train")
    t.add_argument("--new-data", default=None)
    t.add_argument("--version", default=None)
    t.add_argument("--trigger", default="schedule")
    t.add_argument("--no-dvc", action="store_true")
    t.add_argument("--skip-push", action="store_true")
    p = sub.add_parser("publish")
    p.add_argument("--version", required=True)
    p.add_argument("--summary", default="")
    args = ap.parse_args()
    {"train": cmd_train, "publish": cmd_publish}[args.cmd](args)


if __name__ == "__main__":
    main()
