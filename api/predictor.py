"""ONNX Runtime инференс. Сервинг не зависит от PyTorch — образ backend лёгкий."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as ort


@dataclass
class OnnxModel:
    version: str
    path: str
    threshold: float
    session: ort.InferenceSession
    input_name: str
    sha256: str
    metrics: dict

    @classmethod
    def load(cls, path: str, version: str, threads: int = 1) -> "OnnxModel":
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"ONNX-модель не найдена: {path}")
        meta_path = p.with_suffix(".meta.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        session = ort.InferenceSession(str(p), opts, providers=["CPUExecutionProvider"])
        return cls(
            version=version, path=str(p), threshold=float(meta.get("threshold", 0.5)),
            session=session, input_name=session.get_inputs()[0].name,
            sha256=hashlib.sha256(p.read_bytes()).hexdigest()[:12], metrics=meta.get("metrics", {}),
        )

    def predict_proba(self, x: np.ndarray) -> np.ndarray:
        return self.session.run(None, {self.input_name: x.astype(np.float32, copy=False)})[0].reshape(-1)

    def info(self) -> dict:
        return {"version": self.version, "path": self.path, "sha256": self.sha256,
                "threshold": self.threshold, "metrics": self.metrics}


def risk_band(p: float) -> str:
    if p < 0.2:
        return "low"
    if p < 0.5:
        return "medium"
    return "high"
