"""Валидация корректности конвертации в ONNX (quality gate для CI и Airflow).

Проверки:
  1. Структура: onnx.checker (если установлен пакет onnx), имена/формы входа и выхода.
  2. Численная эквивалентность: max |p_torch - p_onnx| <= tol на всём test-наборе.
  3. Эквивалентность решений: доля совпавших классов при рабочем пороге = 100%.
  4. Качество: ROC-AUC ONNX >= min_auc; разница AUC torch vs onnx < 1e-4.
  5. Граничные случаи: batch=1, большой batch, экстремальные значения — без NaN/Inf.
  6. (опционально) --candidate: оптимизированная модель не хуже базовой более чем на max_auc_drop.

Код возврата != 0, если любая проверка провалена.

    python scripts/model/validate_onnx.py --onnx models/credit_nn.onnx --ckpt models/credit_nn.pt
    python scripts/model/validate_onnx.py --onnx models/credit_nn.onnx --candidate models/credit_nn_pruned_int8.onnx
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml
from sklearn.metrics import roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from credit_scoring.bench import ort_session  # noqa: E402
from credit_scoring.schema import FEATURE_ORDER, FEATURE_RANGES, TARGET_COLUMN  # noqa: E402


class Checks:
    def __init__(self):
        self.results = []

    def add(self, name: str, ok: bool, detail) -> None:
        self.results.append({"check": name, "passed": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")

    @property
    def ok(self) -> bool:
        return all(r["passed"] for r in self.results)


def run_onnx(path: str, x: np.ndarray) -> np.ndarray:
    sess = ort_session(path, threads=4)
    return sess.run(None, {sess.get_inputs()[0].name: x})[0].reshape(-1)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--onnx", default="models/credit_nn.onnx")
    p.add_argument("--ckpt", default=None, help="PyTorch чекпойнт для сравнения (нужен torch)")
    p.add_argument("--candidate", default=None, help="оптимизированная ONNX-модель для сравнения с --onnx")
    p.add_argument("--data", default="data/processed/test.csv")
    p.add_argument("--params", default="params.yaml")
    p.add_argument("--report", default="reports/onnx_validation.json")
    args = p.parse_args()

    cfg = yaml.safe_load(Path(args.params).read_text(encoding="utf-8"))["validate"]
    meta = json.loads(Path(args.onnx).with_suffix(".meta.json").read_text(encoding="utf-8"))
    threshold = meta["threshold"]
    df = pd.read_csv(args.data)
    x = df[FEATURE_ORDER].to_numpy(np.float32)
    y = df[TARGET_COLUMN].to_numpy()
    c = Checks()

    # 1. Структура
    try:
        import onnx

        onnx.checker.check_model(onnx.load(args.onnx), full_check=True)
        c.add("onnx.checker", True, "модель валидна")
    except ImportError:
        c.add("onnx.checker", True, "пакет onnx не установлен — проверка пропущена")
    sess = ort_session(args.onnx)
    inp, out = sess.get_inputs()[0], sess.get_outputs()[0]
    c.add("input signature", inp.shape[1] == len(FEATURE_ORDER) and inp.type == "tensor(float)",
          f"{inp.name} {inp.shape} {inp.type}")
    c.add("output signature", out.type == "tensor(float)", f"{out.name} {out.shape}")

    p_onnx = run_onnx(args.onnx, x)
    auc_onnx = roc_auc_score(y, p_onnx)
    c.add("ROC-AUC >= min_auc", auc_onnx >= cfg["min_auc"], f"{auc_onnx:.4f} (min {cfg['min_auc']})")

    # 2-4. Эквивалентность PyTorch
    if args.ckpt:
        import torch

        from credit_scoring.model import load_checkpoint

        model, _ = load_checkpoint(args.ckpt)
        with torch.inference_mode():
            p_torch = model(torch.from_numpy(x)).numpy()
        diff = float(np.abs(p_torch - p_onnx).max())
        c.add("max |torch - onnx|", diff <= cfg["max_abs_diff"], f"{diff:.2e} (tol {cfg['max_abs_diff']:.0e})")
        agree = float(((p_torch >= threshold) == (p_onnx >= threshold)).mean())
        c.add("class agreement", agree == 1.0, f"{agree:.4%}")
        auc_torch = roc_auc_score(y, p_torch)
        c.add("AUC torch == AUC onnx", abs(auc_torch - auc_onnx) < 1e-4, f"{auc_torch:.5f} vs {auc_onnx:.5f}")

    # 5. Граничные случаи
    single = run_onnx(args.onnx, x[:1])
    c.add("batch=1", single.shape == (1,) and abs(single[0] - p_onnx[0]) < 1e-5, f"p={single[0]:.6f}")
    big = run_onnx(args.onnx, np.tile(x, (3, 1)))
    c.add("batch=large", big.shape[0] == 3 * len(x), f"{big.shape[0]} строк")
    lo = np.array([[FEATURE_RANGES[f][0] for f in FEATURE_ORDER]], np.float32)
    hi = np.array([[FEATURE_RANGES[f][1] for f in FEATURE_ORDER]], np.float32)
    ext = run_onnx(args.onnx, np.concatenate([lo, hi]))
    c.add("extreme inputs finite & in [0,1]", bool(np.isfinite(ext).all() and (ext >= 0).all() and (ext <= 1).all()),
          ext.round(4).tolist())

    # 6. Оптимизированный кандидат
    report = {"onnx": args.onnx, "auc": round(auc_onnx, 4)}
    if args.candidate:
        p_cand = run_onnx(args.candidate, x)
        auc_cand = roc_auc_score(y, p_cand)
        drop = auc_onnx - auc_cand
        c.add("candidate AUC drop <= max_auc_drop", drop <= cfg["max_auc_drop"],
              f"{auc_onnx:.4f} -> {auc_cand:.4f} (drop {drop:+.4f})")
        report["candidate"] = {"path": args.candidate, "auc": round(auc_cand, 4)}

    report["checks"] = c.results
    report["passed"] = c.ok
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\nИТОГ:", "ВАЛИДАЦИЯ ПРОЙДЕНА" if c.ok else "ВАЛИДАЦИЯ ПРОВАЛЕНА")
    sys.exit(0 if c.ok else 1)


if __name__ == "__main__":
    main()
