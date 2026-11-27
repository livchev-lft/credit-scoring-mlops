"""Нейросетевая модель кредитного скоринга (PyTorch MLP).

Препроцессинг встроен в граф модели (signed log1p для денежных признаков + стандартизация
через буферы mean/std). Благодаря этому ONNX-артефакт самодостаточен: на вход подаются
«сырые» 23 признака в порядке FEATURE_ORDER, на выходе — вероятность дефолта.
Никакого рассинхрона препроцессинга между обучением и сервингом быть не может.

Архитектура: [23] -> (Linear -> BatchNorm -> ReLU -> Dropout) x N -> Linear -> sigmoid
"""

from typing import List, Sequence

import numpy as np
import torch
from torch import nn

from credit_scoring.schema import MONEY_MASK, N_FEATURES


class Preprocess(nn.Module):
    def __init__(self, mean: np.ndarray | None = None, std: np.ndarray | None = None):
        super().__init__()
        self.register_buffer("money_mask", torch.tensor(MONEY_MASK, dtype=torch.bool))
        self.register_buffer("mean", torch.zeros(N_FEATURES) if mean is None else torch.as_tensor(mean, dtype=torch.float32))
        self.register_buffer("std", torch.ones(N_FEATURES) if std is None else torch.as_tensor(std, dtype=torch.float32))

    @staticmethod
    def signed_log1p(x: torch.Tensor) -> torch.Tensor:
        return torch.sign(x) * torch.log1p(torch.abs(x))

    def transform(self, x: torch.Tensor) -> torch.Tensor:
        return torch.where(self.money_mask, self.signed_log1p(x), x)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return (self.transform(x) - self.mean) / self.std

    def fit(self, x: np.ndarray) -> "Preprocess":
        with torch.no_grad():
            t = self.transform(torch.as_tensor(x, dtype=torch.float32))
            self.mean.copy_(t.mean(0))
            self.std.copy_(t.std(0).clamp_min(1e-6))
        return self


class CreditScoringNet(nn.Module):
    def __init__(self, hidden: Sequence[int] = (128, 64, 32), dropout: float = 0.2):
        super().__init__()
        self.hidden = list(hidden)
        self.dropout = dropout
        self.preprocess = Preprocess()
        layers: List[nn.Module] = []
        prev = N_FEATURES
        for h in hidden:
            layers += [nn.Linear(prev, h), nn.BatchNorm1d(h), nn.ReLU(), nn.Dropout(dropout)]
            prev = h
        self.backbone = nn.Sequential(*layers)
        self.head = nn.Linear(prev, 1)

    def logits(self, x: torch.Tensor) -> torch.Tensor:
        return self.head(self.backbone(self.preprocess(x))).squeeze(-1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """Возвращает вероятность дефолта shape [batch]."""
        return torch.sigmoid(self.logits(x))


class InferenceNet(nn.Module):
    """Граф для сервинга: BatchNorm и стандартизация вмёржены в веса Linear.

    Эквивалентен CreditScoringNet в eval-режиме (расхождение ~1e-6), но без
    BatchNormalization/Sub/Div в графе — в ONNX Runtime это даёт кратное ускорение
    на больших батчах (BN в ORT CPU не фьюзится с Gemm автоматически).
    """

    def __init__(self, preprocess: Preprocess, linears: List[nn.Linear], head: nn.Linear):
        super().__init__()
        self.register_buffer("money_mask", preprocess.money_mask.clone())
        layers: List[nn.Module] = []
        for lin in linears:
            layers += [lin, nn.ReLU()]
        self.backbone = nn.Sequential(*layers)
        self.head = head

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = torch.where(self.money_mask, torch.sign(x) * torch.log1p(torch.abs(x)), x)
        return torch.sigmoid(self.head(self.backbone(x)).squeeze(-1))


@torch.no_grad()
def fuse_for_inference(model: CreditScoringNet) -> InferenceNet:
    """Folding: (x-mean)/std -> Linear -> BN  ==>  одна Linear с пересчитанными W, b."""
    model.eval()
    mods = list(model.backbone)
    linears = []
    mean, std = model.preprocess.mean, model.preprocess.std
    for i in range(0, len(mods), 4):
        lin, bn = mods[i], mods[i + 1]
        w, b = lin.weight.clone(), lin.bias.clone()
        if i == 0:  # стандартизация входа: W (x - m)/s + b = (W/s) x + (b - W m/s)
            b = b - (w * (mean / std)).sum(1)
            w = w / std
        scale = bn.weight / torch.sqrt(bn.running_var + bn.eps)
        fused = nn.Linear(w.shape[1], w.shape[0])
        fused.weight.copy_(w * scale[:, None])
        fused.bias.copy_((b - bn.running_mean) * scale + bn.bias)
        linears.append(fused)
    head = nn.Linear(model.head.in_features, 1)
    head.load_state_dict(model.head.state_dict())
    return InferenceNet(model.preprocess, linears, head).eval()


def save_checkpoint(model: CreditScoringNet, path: str, extra: dict | None = None) -> None:
    torch.save(
        {"state_dict": model.state_dict(), "hidden": model.hidden, "dropout": model.dropout,
         **(extra or {})},
        path,
    )


def load_checkpoint(path: str, map_location: str = "cpu") -> tuple[CreditScoringNet, dict]:
    ckpt = torch.load(path, map_location=map_location, weights_only=False)
    model = CreditScoringNet(hidden=ckpt["hidden"], dropout=ckpt["dropout"])
    model.load_state_dict(ckpt["state_dict"])
    model.eval()
    return model, ckpt
