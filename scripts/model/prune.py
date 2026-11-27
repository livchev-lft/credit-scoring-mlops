"""Оптимизация модели в PyTorch: structured pruning + dynamic INT8 quantization.

1) Structured pruning — физически удаляем prune_ratio нейронов в каждом скрытом слое
   (по важности = L1-норма входящих весов с учётом BN-масштаба x L1-норма исходящих весов),
   затем короткий fine-tune. В отличие от unstructured-pruning (зануление весов), это реально
   уменьшает матрицы и ускоряет инференс без специальных sparse-ядер.
2) Dynamic INT8 quantization (torch.ao) — веса Linear в int8, активации квантуются на лету.

Результат:
  models/credit_nn_pruned.pt, models/credit_nn_pruned.onnx (+ .meta.json)
  reports/optimization_torch.json — размер/качество/латентность до и после

    python scripts/model/prune.py
"""

import argparse
import io
import json
import sys
from pathlib import Path

import pandas as pd
import torch
import yaml
from sklearn.metrics import roc_auc_score
from torch import nn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts" / "model"))
from onnx_conversion import export  # noqa: E402

from credit_scoring.bench import time_fn  # noqa: E402
from credit_scoring.model import CreditScoringNet, fuse_for_inference, load_checkpoint, save_checkpoint  # noqa: E402
from credit_scoring.train import best_threshold, classification_metrics, fit, predict_proba, xy  # noqa: E402


@torch.no_grad()
def structured_prune(model: CreditScoringNet, ratio: float) -> CreditScoringNet:
    mods = list(model.backbone)
    lin_bn = [(mods[i], mods[i + 1]) for i in range(0, len(mods), 4)]
    nexts = [lb[0] for lb in lin_bn[1:]] + [model.head]

    keeps = []
    for (lin, bn), nxt in zip(lin_bn, nexts, strict=False):
        bn_scale = (bn.weight / torch.sqrt(bn.running_var + bn.eps)).abs()
        importance = lin.weight.abs().sum(1) * bn_scale * nxt.weight.abs().sum(0)
        n_keep = max(4, int(round(lin.out_features * (1 - ratio))))
        keeps.append(torch.sort(torch.topk(importance, n_keep).indices).values)

    pruned = CreditScoringNet(hidden=[len(k) for k in keeps], dropout=model.dropout)
    pruned.preprocess.load_state_dict(model.preprocess.state_dict())
    new_mods = list(pruned.backbone)
    prev_keep = torch.arange(lin_bn[0][0].in_features)
    for idx, ((lin, bn), keep) in enumerate(zip(lin_bn, keeps, strict=False)):
        nl, nb = new_mods[idx * 4], new_mods[idx * 4 + 1]
        nl.weight.copy_(lin.weight[keep][:, prev_keep])
        nl.bias.copy_(lin.bias[keep])
        for attr in ("weight", "bias", "running_mean", "running_var"):
            getattr(nb, attr).copy_(getattr(bn, attr)[keep])
        prev_keep = keep
    pruned.head.weight.copy_(model.head.weight[:, prev_keep])
    pruned.head.bias.copy_(model.head.bias)
    return pruned.eval()


def state_size_kb(model: nn.Module) -> float:
    buf = io.BytesIO()
    torch.save(model.state_dict(), buf)
    return round(buf.tell() / 1024, 1)


def count_linear_weights(model: nn.Module) -> int:
    """Число весов во всех Linear (в т.ч. квантованных, где weight — метод)."""
    total = 0
    for m in model.modules():
        if type(m).__name__ == "Linear":  # nn.Linear и torch.ao...dynamic.Linear
            w = m.weight() if callable(m.weight) else m.weight
            total += w.numel()
    return total


def profile(name: str, model: nn.Module, x_te, y_te, threshold: float, x_bench) -> dict:
    torch.set_num_threads(1)
    with torch.inference_mode():
        p = model(torch.from_numpy(x_te)).numpy()
        x1, x256 = torch.from_numpy(x_bench[:1]), torch.from_numpy(x_bench[:256])
        lat1 = time_fn(lambda: model(x1))
        lat256 = time_fn(lambda: model(x256))
    row = {"variant": name, "size_kb": state_size_kb(model),
           "n_weights": count_linear_weights(model),
           **classification_metrics(y_te, p, threshold),
           "p50_ms_batch1": lat1["p50_ms"], "p50_ms_batch256": lat256["p50_ms"]}
    print(row)
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", default="models/credit_nn.pt")
    ap.add_argument("--params", default="params.yaml")
    ap.add_argument("--data", default="data/processed")
    ap.add_argument("--out", default="models/credit_nn_pruned.pt")
    ap.add_argument("--report", default="reports/optimization_torch.json")
    args = ap.parse_args()

    params = yaml.safe_load(Path(args.params).read_text(encoding="utf-8"))
    opt_cfg, train_cfg = params["optimize"], params["train"]
    torch.manual_seed(train_cfg["seed"])

    data = Path(args.data)
    x_tr, y_tr = xy(pd.read_csv(data / "train.csv"))
    x_val, y_val = xy(pd.read_csv(data / "val.csv"))
    x_te, y_te = xy(pd.read_csv(data / "test.csv"))

    base, ckpt = load_checkpoint(args.ckpt)
    rows = [profile("fp32 (baseline)", base, x_te, y_te, ckpt["threshold"], x_te)]

    # --- structured pruning + fine-tune
    pruned = structured_prune(base, opt_cfg["prune_ratio"])
    auc_before_ft = roc_auc_score(y_te, predict_proba(pruned, x_te))
    print(f"pruned {base.hidden} -> {pruned.hidden}; AUC до fine-tune: {auc_before_ft:.4f}")
    torch.set_num_threads(4)
    ft_cfg = {**train_cfg, "epochs": opt_cfg["finetune_epochs"], "lr": train_cfg["lr"] / 3, "patience": 5}
    pruned = fit(pruned, x_tr, y_tr, x_val, y_val, ft_cfg)
    thr_pruned = best_threshold(y_val, predict_proba(pruned, x_val))
    rows.append(profile(f"pruned {int(opt_cfg['prune_ratio'] * 100)}% {pruned.hidden}",
                        pruned, x_te, y_te, thr_pruned, x_te))

    # --- dynamic INT8 quantization (на графе с вмёрженным BN — так квантуются все Linear)
    for name, model, thr in (("fp32 + int8", base, ckpt["threshold"]),
                             ("pruned + int8", pruned, thr_pruned)):
        q = torch.ao.quantization.quantize_dynamic(fuse_for_inference(model), {nn.Linear}, dtype=torch.qint8)
        rows.append(profile(name, q, x_te, y_te, thr, x_te))

    # --- сохранение pruned-модели и её ONNX
    metrics = classification_metrics(y_te, predict_proba(pruned, x_te), thr_pruned)
    save_checkpoint(pruned, args.out, extra={"threshold": thr_pruned, "metrics": metrics,
                                             "pruned_from": base.hidden})
    onnx_out = str(Path(args.out).with_suffix(".onnx"))
    export(fuse_for_inference(pruned), onnx_out, params["onnx"]["opset"])
    Path(onnx_out).with_suffix(".meta.json").write_text(json.dumps(
        {"threshold": thr_pruned, "metrics": metrics, "hidden": pruned.hidden,
         "input": "features", "output": "default_probability"}, indent=2), encoding="utf-8")
    print(f"[OK] {args.out}, {onnx_out}")

    Path(args.report).write_text(json.dumps({
        "prune_ratio": opt_cfg["prune_ratio"], "auc_pruned_before_finetune": round(auc_before_ft, 4),
        "torch_threads": 1, "variants": rows}, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
