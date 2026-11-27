"""INT8-квантизация ONNX-моделей (onnxruntime.quantization) и сравнение всех ONNX-вариантов.

Не требует PyTorch — запускается в CI (job `model-optimize`) и в trainer-образе.
Нужны пакеты `onnx` и `onnxruntime`.

    python scripts/model/quantize_onnx.py
Выход: models/*_int8.onnx, reports/optimization_onnx.json
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import f1_score, roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from credit_scoring.bench import ort_session, time_fn  # noqa: E402
from credit_scoring.schema import FEATURE_ORDER, TARGET_COLUMN  # noqa: E402

VARIANTS = {
    "onnx fp32 (naive export)": "models/credit_nn_unfused.onnx",
    "onnx fp32 (BN fused)": "models/credit_nn.onnx",
    "onnx pruned fp32": "models/credit_nn_pruned.onnx",
}


def quantize(src: str) -> str | None:
    try:
        from onnxruntime.quantization import QuantType, quantize_dynamic
        from onnxruntime.quantization.shape_inference import quant_pre_process
    except ImportError as exc:
        print(f"[SKIP] квантизация недоступна ({exc}); установите пакет onnx")
        return None
    pre = src.replace(".onnx", "_pre.onnx")
    dst = src.replace(".onnx", "_int8.onnx")
    quant_pre_process(src, pre, skip_symbolic_shape=True)
    quantize_dynamic(pre, dst, weight_type=QuantType.QInt8, per_channel=True)
    Path(pre).unlink(missing_ok=True)
    meta = Path(src).with_suffix(".meta.json")
    if meta.exists():
        Path(dst).with_suffix(".meta.json").write_text(meta.read_text(encoding="utf-8"), encoding="utf-8")
    return dst


def evaluate(name: str, path: str, x: np.ndarray, y: np.ndarray) -> dict:
    meta_path = Path(path).with_suffix(".meta.json")
    thr = json.loads(meta_path.read_text(encoding="utf-8"))["threshold"] if meta_path.exists() else 0.5
    sess = ort_session(path, threads=1)
    name_in = sess.get_inputs()[0].name
    p = sess.run(None, {name_in: x})[0].reshape(-1)
    x1, x256 = x[:1], x[:256]
    row = {
        "variant": name, "path": path, "size_kb": round(Path(path).stat().st_size / 1024, 1),
        "roc_auc": round(float(roc_auc_score(y, p)), 4), "f1": round(float(f1_score(y, p >= thr)), 4),
        "p50_ms_batch1": time_fn(lambda: sess.run(None, {name_in: x1}))["p50_ms"],
        "p50_ms_batch256": time_fn(lambda: sess.run(None, {name_in: x256}))["p50_ms"],
    }
    print(row)
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/processed/test.csv")
    ap.add_argument("--report", default="reports/optimization_onnx.json")
    args = ap.parse_args()

    df = pd.read_csv(args.data)
    x, y = df[FEATURE_ORDER].to_numpy(np.float32), df[TARGET_COLUMN].to_numpy()

    variants = {k: v for k, v in VARIANTS.items() if Path(v).exists()}
    for src_name, src in [("onnx fp32 (BN fused)", "models/credit_nn.onnx"),
                          ("onnx pruned fp32", "models/credit_nn_pruned.onnx")]:
        if Path(src).exists() and (dst := quantize(src)):
            variants[src_name.replace("fp32", "int8").replace(" (BN fused)", "")] = dst

    rows = [evaluate(n, p, x, y) for n, p in variants.items()]
    import platform

    import onnxruntime

    env = {"platform": platform.platform(), "python": platform.python_version(), "onnxruntime": onnxruntime.__version__}
    Path(args.report).write_text(json.dumps({"ort_threads": 1, "env": env, "variants": rows}, indent=2,
                                            ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
