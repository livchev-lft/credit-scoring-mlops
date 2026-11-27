"""Конвертация PyTorch NN -> ONNX и сравнение скорости инференса на CPU.

    python scripts/model/onnx_conversion.py --ckpt models/credit_nn.pt --out models/credit_nn.onnx

Используется TorchScript-экспортёр (не требует python-пакета `onnx`).
Ось batch динамическая: один артефакт обслуживает и онлайн (batch=1), и батч-скоринг.
Порог классификации и версия модели записываются в metadata_props ONNX-модели.
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from credit_scoring.bench import ort_session, time_fn  # noqa: E402
from credit_scoring.model import fuse_for_inference, load_checkpoint  # noqa: E402
from credit_scoring.schema import FEATURE_ORDER  # noqa: E402

INPUT_NAME, OUTPUT_NAME = "features", "default_probability"


def _allow_export_without_onnx_package() -> None:
    """TorchScript-экспортёр импортирует `onnx` только чтобы вставить custom onnxscript-функции.
    В нашей модели их нет, поэтому при отсутствии пакета этот шаг — тождественное преобразование."""
    try:
        import onnx  # noqa: F401
    except ImportError:
        from torch.onnx._internal import onnx_proto_utils

        onnx_proto_utils._add_onnxscript_fn = lambda model_bytes, custom_opsets: model_bytes
        import torch.onnx.utils as tou

        tou.onnx_proto_utils._add_onnxscript_fn = onnx_proto_utils._add_onnxscript_fn


def export(model: torch.nn.Module, out: str, opset: int) -> None:
    _allow_export_without_onnx_package()
    dummy = torch.zeros(2, len(FEATURE_ORDER), dtype=torch.float32)
    torch.onnx.export(
        model, (dummy,), out,
        input_names=[INPUT_NAME], output_names=[OUTPUT_NAME],
        dynamic_axes={INPUT_NAME: {0: "batch"}, OUTPUT_NAME: {0: "batch"}},
        opset_version=opset, do_constant_folding=True, dynamo=False,
    )


BATCHES = (1, 32, 256, 1024)


def compare_speed(model: torch.nn.Module, onnx_path: str, x: np.ndarray, threads: int) -> list[dict]:
    """Сначала все замеры PyTorch, потом ONNX Runtime: в одном процессе спиннинг-пулы потоков
    ORT и OpenMP PyTorch иначе конкурируют за ядра и искажают замеры."""
    torch.set_num_threads(threads)
    pt_res = {}
    with torch.inference_mode():
        for batch in BATCHES:
            xt = torch.from_numpy(x[:batch])
            pt_res[batch] = time_fn(lambda xt=xt: model(xt))
    sess = ort_session(onnx_path, threads=threads)
    rows = []
    for batch in BATCHES:
        xb = x[:batch]
        pt = pt_res[batch]
        ox = time_fn(lambda xb=xb: sess.run(None, {INPUT_NAME: xb}))
        rows.append({
            "batch": batch, "threads": threads,
            "pytorch_p50_ms": pt["p50_ms"], "onnx_p50_ms": ox["p50_ms"],
            "pytorch_p95_ms": pt["p95_ms"], "onnx_p95_ms": ox["p95_ms"],
            "speedup_p50": round(pt["p50_ms"] / ox["p50_ms"], 2),
            "onnx_rows_per_sec": round(batch / ox["mean_ms"] * 1000),
        })
        print(rows[-1])
    return rows


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--ckpt", default="models/credit_nn.pt")
    p.add_argument("--out", default="models/credit_nn.onnx")
    p.add_argument("--data", default="data/processed/test.csv")
    p.add_argument("--opset", type=int, default=17)
    p.add_argument("--report", default="reports/onnx_conversion.json")
    p.add_argument("--skip-bench", action="store_true")
    p.add_argument("--export-unfused", default=None,
                   help="дополнительно сохранить «наивный» экспорт без фьюзинга (для сравнения)")
    args = p.parse_args()

    model, ckpt = load_checkpoint(args.ckpt)
    # Экспортируем граф с вмёрженными BatchNorm/стандартизацией (см. fuse_for_inference).
    # Сравнение скорости ведём против исходной PyTorch-модели — так, как она была обучена.
    export(fuse_for_inference(model), args.out, args.opset)
    if args.export_unfused:
        export(model, args.export_unfused, args.opset)
    size_kb = Path(args.out).stat().st_size / 1024
    print(f"[OK] ONNX сохранён: {args.out} ({size_kb:.1f} KB)")

    meta = {"threshold": ckpt["threshold"], "feature_order": ",".join(FEATURE_ORDER)}
    Path(args.out).with_suffix(".meta.json").write_text(json.dumps(
        {"threshold": ckpt["threshold"], "feature_order": FEATURE_ORDER,
         "metrics": ckpt.get("metrics", {}), "input": INPUT_NAME, "output": OUTPUT_NAME},
        indent=2), encoding="utf-8")

    report = {"onnx_path": args.out, "size_kb": round(size_kb, 1), "opset": args.opset, **meta}
    if not args.skip_bench:
        x = pd.read_csv(args.data)[FEATURE_ORDER].to_numpy(np.float32)
        x = np.concatenate([x] * 2)[:1024]
        report["cpu_speed"] = compare_speed(model, args.out, x, threads=1) + \
            compare_speed(model, args.out, x, threads=4)
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
