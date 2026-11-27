"""Мониторинг дрифта: Evidently AI + собственные статтесты, метрики в Prometheus Pushgateway.

Источники текущих данных:
  --source csv   --current data/processed/current.csv        (демо / батч-выгрузка из DWH)
  --source loki  --window-hours 24                           (логи предсказаний API за окно)

Что считается:
  1. Data drift по 23 признакам (Evidently DataDriftPreset; fallback — те же тесты в credit_scoring.drift).
  2. Prediction drift — PSI распределения вероятностей (reference vs current).
  3. Concept drift / performance decay — ROC-AUC/F1 на размеченных данных (если есть таргет:
     в проде метки дефолта приходят с лагом ~1 мес. из DWH, файл --labeled).

Выход:
  reports/drift/drift_report.html  — HTML-отчёт Evidently (или упрощённый, если Evidently недоступен)
  reports/drift/drift_summary.json — сводка (её же читает Airflow для решения о переобучении)
  Pushgateway: credit_scoring_* метрики (дашборд «Модель и дрифт», алерты DataDriftDetected и др.)

    python scripts/monitoring/drift_monitor.py --source csv --current data/processed/current.csv
"""

import argparse
import io
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from credit_scoring.drift import data_drift, performance, prediction_drift  # noqa: E402
from credit_scoring.schema import CATEGORICAL_FEATURES, FEATURE_ORDER, NUMERIC_FEATURES, TARGET_COLUMN  # noqa: E402


# ---------------------------------------------------------------- загрузка данных
def read_any(path: str) -> pd.DataFrame:
    if path.startswith("s3://"):
        import boto3

        bucket, key = path[5:].split("/", 1)
        s3 = boto3.client("s3", endpoint_url=os.environ.get("AWS_ENDPOINT_URL", "https://storage.yandexcloud.net"))
        return pd.read_csv(io.BytesIO(s3.get_object(Bucket=bucket, Key=key)["Body"].read()))
    return pd.read_csv(path)


def load_from_loki(url: str, hours: float, limit: int = 50_000) -> pd.DataFrame:
    """Читает логи предсказаний (logger=predictions, LOG_FEATURES=true) из Loki за окно."""
    import httpx

    end = time.time_ns()
    start = end - int(hours * 3600 * 1e9)
    rows: list[dict] = []
    query = '{app="credit-scoring-api", logger="predictions"} | json'
    while len(rows) < limit:
        r = httpx.get(f"{url}/loki/api/v1/query_range", timeout=60, params={
            "query": query, "start": start, "end": end, "limit": 5000, "direction": "backward"})
        r.raise_for_status()
        streams = r.json()["data"]["result"]
        batch = [json.loads(line) for s in streams for _, line in s["values"]]
        if not batch:
            break
        for rec in batch:
            if isinstance(rec.get("features"), dict):
                rows.append({**rec["features"], "probability": rec.get("probability"),
                             "model_version": rec.get("model_version")})
        end = min(int(ts) for s in streams for ts, _ in s["values"]) - 1
    if not rows:
        raise SystemExit("Loki не вернул логов предсказаний за окно — проверьте LOG_FEATURES=true")
    return pd.DataFrame(rows)


def score_onnx(model_path: str, df: pd.DataFrame) -> tuple[np.ndarray, float]:
    import onnxruntime as ort

    meta = json.loads(Path(model_path).with_suffix(".meta.json").read_text(encoding="utf-8"))
    sess = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
    p = sess.run(None, {sess.get_inputs()[0].name: df[FEATURE_ORDER].to_numpy(np.float32)})[0].reshape(-1)
    return p, float(meta["threshold"])


# ---------------------------------------------------------------- Evidently
def evidently_report(reference: pd.DataFrame, current: pd.DataFrame, html_path: Path) -> dict | None:
    """Строит отчёт Evidently (API >= 0.7, с fallback на legacy API). None — если Evidently недоступен."""
    ref, cur = reference[FEATURE_ORDER + ["prediction"]], current[FEATURE_ORDER + ["prediction"]]
    try:
        from evidently import DataDefinition, Dataset, Report
        from evidently.presets import DataDriftPreset

        definition = DataDefinition(numerical_columns=NUMERIC_FEATURES + ["prediction"],
                                    categorical_columns=CATEGORICAL_FEATURES)
        snapshot = Report([DataDriftPreset()]).run(
            current_data=Dataset.from_pandas(cur, data_definition=definition),
            reference_data=Dataset.from_pandas(ref, data_definition=definition))
        snapshot.save_html(str(html_path))
        share = None
        for m in snapshot.dict().get("metrics", []):
            if "DriftedColumnsCount" in str(m.get("metric_id", "")):
                share = float(m["value"]["share"])
        return {"engine": "evidently>=0.7", "drift_share": share}
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] Evidently 0.7 API: {exc}")
    try:
        from evidently.metric_preset import DataDriftPreset
        from evidently.pipeline.column_mapping import ColumnMapping
        from evidently.report import Report

        report = Report(metrics=[DataDriftPreset()])
        report.run(reference_data=ref, current_data=cur, column_mapping=ColumnMapping(
            numerical_features=NUMERIC_FEATURES, categorical_features=CATEGORICAL_FEATURES, prediction="prediction"))
        report.save_html(str(html_path))
        res = report.as_dict()["metrics"][0]["result"]
        return {"engine": "evidently-legacy", "drift_share": float(res["share_of_drifted_columns"])}
    except Exception as exc:  # noqa: BLE001
        print(f"[INFO] Evidently недоступен ({type(exc).__name__}: {exc}); HTML-отчёт строится встроенным генератором")
        return None


def fallback_html(summary: dict, html_path: Path) -> None:
    dd = summary["data_drift"]
    rows = "".join(
        f"<tr class='{'drift' if f['drifted'] else ''}'><td>{f['feature']}</td><td>{f['kind']}</td><td>{f['method']}</td>"
        f"<td>{f['score']:.4f}</td><td>{f['threshold']}</td><td>{f['ref_mean']}</td><td>{f['cur_mean']}</td>"
        f"<td>{'ДА' if f['drifted'] else 'нет'}</td></tr>"
        for f in sorted(dd["features"], key=lambda x: -x["score"]))
    perf = summary.get("performance") or {}
    perf_html = "".join(f"<tr><td>{k}</td><td>{v.get('reference', {}).get('roc_auc', '—')}</td>"
                        f"<td>{v.get('current', {}).get('roc_auc', '—')}</td></tr>" for k, v in perf.items())
    html_path.write_text(f"""<!doctype html><meta charset="utf-8"><title>Drift report</title>
<style>body{{font:14px system-ui;margin:24px;color:#1d2330}}table{{border-collapse:collapse}}td,th{{padding:4px 10px;border-bottom:1px solid #e5e7eb;text-align:left}}
tr.drift{{background:#fdecea}}.kpi{{display:inline-block;margin-right:32px}}.kpi b{{font-size:28px;display:block}}</style>
<h1>Мониторинг дрифта · {summary['timestamp']}</h1>
<div class="kpi"><b>{dd['drift_share']:.0%}</b>доля дрейфующих признаков ({dd['n_drifted']}/{len(dd['features'])})</div>
<div class="kpi"><b>{summary['prediction_drift']['psi']:.3f}</b>PSI предсказаний</div>
<div class="kpi"><b>{'ДА' if summary['drift_detected'] else 'нет'}</b>требуется переобучение</div>
<h2>Признаки</h2><table><tr><th>признак</th><th>тип</th><th>метод</th><th>score</th><th>порог</th><th>mean ref</th><th>mean cur</th><th>дрифт</th></tr>{rows}</table>
<h2>Качество (concept drift)</h2><table><tr><th>окно</th><th>AUC reference</th><th>AUC current</th></tr>{perf_html}</table>
<p>n_reference={dd['n_reference']}, n_current={dd['n_current']}</p>""", encoding="utf-8")


# ---------------------------------------------------------------- публикация
def push_metrics(gateway: str, summary: dict, env: str) -> None:
    from prometheus_client import CollectorRegistry, Gauge, push_to_gateway

    reg = CollectorRegistry()
    Gauge("credit_scoring_data_drift_share", "Доля дрейфующих признаков", registry=reg).set(summary["drift_share"])
    Gauge("credit_scoring_dataset_drift", "1 = датасет дрейфует", registry=reg).set(int(summary["data_drift"]["dataset_drift"]))
    g = Gauge("credit_scoring_feature_drift_score", "Drift score признака", ["feature", "method"], registry=reg)
    for f in summary["data_drift"]["features"]:
        g.labels(f["feature"], f["method"]).set(f["score"])
    Gauge("credit_scoring_prediction_drift_score", "PSI предсказаний", registry=reg).set(summary["prediction_drift"]["psi"])
    Gauge("credit_scoring_drift_detected", "1 = нужен retrain", registry=reg).set(int(summary["drift_detected"]))
    auc = Gauge("credit_scoring_model_roc_auc", "ROC-AUC", ["window"], registry=reg)
    f1 = Gauge("credit_scoring_model_f1", "F1", ["window"], registry=reg)
    for window, vals in (summary.get("performance") or {}).items():
        if "current" in vals:
            auc.labels(window).set(vals["current"]["roc_auc"])
            f1.labels(window).set(vals["current"]["f1"])
    Gauge("credit_scoring_drift_last_run_timestamp_seconds", "Время последнего прогона", registry=reg).set_to_current_time()
    push_to_gateway(gateway, job="drift-monitor", grouping_key={"environment": env}, registry=reg)
    print(f"[OK] метрики отправлены в {gateway}")


def upload(bucket: str, files: list[Path]) -> None:
    import boto3

    s3 = boto3.client("s3", endpoint_url=os.environ.get("AWS_ENDPOINT_URL", "https://storage.yandexcloud.net"))
    prefix = datetime.now(timezone.utc).strftime("%Y/%m/%d/%H%M")
    for f in files:
        s3.upload_file(str(f), bucket, f"{prefix}/{f.name}")
    print(f"[OK] отчёты загружены в s3://{bucket}/{prefix}/")


# ---------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["csv", "loki"], default="csv")
    ap.add_argument("--reference", default="data/processed/train.csv")
    ap.add_argument("--current", default="data/processed/current.csv")
    ap.add_argument("--labeled", default=None, help="CSV с фактическими исходами (для concept drift)")
    ap.add_argument("--baseline", default="data/processed/test.csv",
                    help="отложенная выборка для эталонного качества (не train — там оценка завышена)")
    ap.add_argument("--window-hours", type=float, default=24)
    ap.add_argument("--loki-url", default=os.environ.get("LOKI_URL", "http://localhost:3100"))
    ap.add_argument("--model", default="models/credit_nn.onnx")
    ap.add_argument("--sample-reference", type=int, default=5000)
    ap.add_argument("--drift-threshold", type=float, default=float(os.environ.get("DRIFT_THRESHOLD", 0.3)))
    ap.add_argument("--auc-floor", type=float, default=0.74)
    ap.add_argument("--out-dir", default="reports/drift")
    ap.add_argument("--pushgateway", default=os.environ.get("PUSHGATEWAY_URL"))
    ap.add_argument("--report-bucket", default=None)
    ap.add_argument("--output", default=None, help="куда записать сводку для Airflow XCom")
    args = ap.parse_args()

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    reference = read_any(args.reference)
    if len(reference) > args.sample_reference:
        reference = reference.sample(args.sample_reference, random_state=42)
    current = load_from_loki(args.loki_url, args.window_hours) if args.source == "loki" else read_any(args.current)
    print(f"reference={len(reference)} current={len(current)}")

    reference["prediction"], threshold = score_onnx(args.model, reference)
    if "probability" in current.columns and current["probability"].notna().all():
        current["prediction"] = current["probability"].astype(float)
    else:
        current["prediction"], _ = score_onnx(args.model, current)

    dd = data_drift(reference, current, args.drift_threshold)
    pdrift = prediction_drift(reference["prediction"].to_numpy(), current["prediction"].to_numpy())

    perf = {}
    labeled = read_any(args.labeled) if args.labeled else (current if TARGET_COLUMN in current.columns else None)
    if labeled is not None:
        if "prediction" not in labeled.columns:
            labeled["prediction"], _ = score_onnx(args.model, labeled)
        baseline = read_any(args.baseline) if Path(args.baseline).exists() or args.baseline.startswith("s3://") else reference
        baseline["prediction"], _ = score_onnx(args.model, baseline)
        perf["labeled_30d"] = {
            "reference": performance(baseline[TARGET_COLUMN].to_numpy(), baseline["prediction"].to_numpy(), threshold),
            "current": performance(labeled[TARGET_COLUMN].to_numpy(), labeled["prediction"].to_numpy(), threshold),
        }

    html = out / "drift_report.html"
    ev = evidently_report(reference, current, html)
    drift_share = ev["drift_share"] if ev and ev.get("drift_share") is not None else dd["drift_share"]
    auc_now = perf.get("labeled_30d", {}).get("current", {}).get("roc_auc")
    reasons = []
    if drift_share > args.drift_threshold:
        reasons.append(f"data drift share {drift_share:.2f} > {args.drift_threshold}")
    if pdrift["drifted"]:
        reasons.append(f"prediction PSI {pdrift['psi']:.3f} > 0.1")
    if auc_now is not None and auc_now < args.auc_floor:
        reasons.append(f"ROC-AUC {auc_now:.3f} < {args.auc_floor} (concept drift)")

    summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "engine": ev["engine"] if ev else "builtin (scipy)",
        "drift_share": round(drift_share, 4),
        "drift_detected": bool(reasons), "reasons": reasons,
        "top_drifted": [f["feature"] for f in sorted(dd["features"], key=lambda f: -f["score"]) if f["drifted"]][:10],
        "prediction_drift": pdrift, "performance": perf, "data_drift": dd,
    }
    if not ev:
        fallback_html(summary, html)
    (out / "drift_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(json.dumps({k: summary[k] for k in
                                                 ("drift_detected", "drift_share", "reasons", "top_drifted")}),
                                     encoding="utf-8")

    print(json.dumps({k: summary[k] for k in ("engine", "drift_share", "drift_detected", "reasons", "top_drifted")},
                     indent=2, ensure_ascii=False))
    if perf:
        print("performance:", json.dumps(perf["labeled_30d"], ensure_ascii=False))
    if args.pushgateway:
        push_metrics(args.pushgateway, summary, os.environ.get("ENVIRONMENT", "local"))
    if args.report_bucket:
        upload(args.report_bucket, [html, out / "drift_summary.json"])


if __name__ == "__main__":
    main()
