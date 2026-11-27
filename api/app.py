"""Credit Scoring API (FastAPI + ONNX Runtime).

Эндпоинты:
  POST /v1/predict         — скоринг одной заявки (A/B / shadow, кеш Redis)
  POST /v1/predict/batch   — пакетный скоринг (до MAX_BATCH заявок)
  GET  /v1/model           — метаданные загруженных моделей
  GET  /health/live        — liveness (процесс жив)
  GET  /health/ready       — readiness (модель загружена и отвечает)
  GET  /metrics            — Prometheus

Запуск: uvicorn api.app:app --host 0.0.0.0 --port 8000
"""

import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, create_model

from api import metrics as m
from api.cache import PredictionCache
from api.config import settings
from api.logging_conf import configure
from api.predictor import OnnxModel, risk_band
from api.routing import assign_variant
from credit_scoring import __version__
from credit_scoring.schema import FEATURE_ORDER, FEATURE_RANGES

configure(settings.log_level)
log = logging.getLogger("api")
pred_log = logging.getLogger("predictions")  # отдельный логгер: по нему Loki/дрифт-монитор фильтруют события

# --- Схема запроса генерируется из единого описания признаков (schema.py) ---
Features = create_model(
    "Features",
    __config__=ConfigDict(extra="forbid"),
    **{f: (float, Field(..., ge=FEATURE_RANGES[f][0], le=FEATURE_RANGES[f][1])) for f in FEATURE_ORDER},
)


class PredictRequest(BaseModel):
    client_id: str | None = Field(None, max_length=128, description="ID клиента для sticky A/B")
    features: Features  # type: ignore[valid-type]


class BatchRequest(BaseModel):
    items: list[PredictRequest] = Field(..., min_length=1)


class PredictResponse(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    request_id: str
    model_version: str
    variant: str
    probability: float
    decision: str
    risk_band: str
    threshold: float
    cached: bool = False


class State:
    champion: OnnxModel | None = None
    challenger: OnnxModel | None = None
    cache: PredictionCache | None = None


state = State()


def load_models() -> None:
    model_dir = Path(settings.model_dir)
    state.champion = OnnxModel.load(str(model_dir / settings.champion_model), settings.champion_version,
                                    settings.ort_threads)
    m.MODEL_INFO.labels("champion", state.champion.version, state.champion.sha256).set(1)
    state.challenger = None
    if settings.challenger_mode in ("ab", "shadow") and settings.challenger_model:
        state.challenger = OnnxModel.load(str(model_dir / settings.challenger_model),
                                          settings.challenger_version, settings.ort_threads)
        m.MODEL_INFO.labels("challenger", state.challenger.version, state.challenger.sha256).set(1)
    log.info("models loaded", extra={"champion": state.champion.info(),
                                     "challenger": state.challenger.info() if state.challenger else None,
                                     "challenger_mode": settings.challenger_mode})


@asynccontextmanager
async def lifespan(_: FastAPI):
    load_models()
    state.cache = PredictionCache(settings.redis_url, settings.cache_ttl_seconds)
    yield


app = FastAPI(title="Credit Scoring API", version=__version__, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"], allow_headers=["*"])


@app.middleware("http")
async def observe(request: Request, call_next):
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        m.REQUESTS.labels(request.method, request.url.path, "500").inc()
        log.exception("unhandled error", extra={"path": request.url.path})
        return JSONResponse({"detail": "internal error"}, status_code=500)
    route = request.scope.get("route")
    endpoint = route.path if route else "unmatched"
    if endpoint not in ("/metrics", "/health/live", "/health/ready"):
        m.LATENCY.labels(endpoint).observe(time.perf_counter() - started)
    m.REQUESTS.labels(request.method, endpoint, str(response.status_code)).inc()
    return response


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    m.VALIDATION_ERRORS.inc()
    log.warning("validation error", extra={"path": request.url.path, "errors": exc.errors()[:5]})
    return await request_validation_exception_handler(request, exc)


def check_api_key(x_api_key: str | None = Header(None)) -> None:
    if settings.api_key and x_api_key != settings.api_key:
        raise HTTPException(status_code=401, detail="invalid api key")


def _score(model: OnnxModel, x: np.ndarray) -> np.ndarray:
    t0 = time.perf_counter()
    p = model.predict_proba(x)
    m.INFERENCE_LATENCY.labels(model.version).observe(time.perf_counter() - t0)
    return p


def _decide(p: float, thr: float) -> str:
    return "reject" if p >= thr else "approve"


def _score_items(items: list[PredictRequest]) -> list[PredictResponse]:
    assert state.champion is not None
    x = np.array([[getattr(it.features, f) for f in FEATURE_ORDER] for it in items], dtype=np.float32)
    challenger, mode = state.challenger, settings.challenger_mode
    variants = [assign_variant(it.client_id, settings.ab_weight) if challenger and mode == "ab" else "champion"
                for it in items]

    results: list[PredictResponse | None] = [None] * len(items)
    to_score = {"champion": [], "challenger": []}
    for i, v in enumerate(variants):
        model = challenger if v == "challenger" else state.champion
        cached = state.cache.get(state.cache.key(model.version, x[i])) if state.cache else None
        if cached:
            m.CACHE.labels("hit").inc()
            results[i] = PredictResponse(**{**cached, "request_id": str(uuid.uuid4()), "cached": True})
        else:
            if state.cache and state.cache.enabled:
                m.CACHE.labels("miss").inc()
            to_score[v].append(i)

    for v, idx in to_score.items():
        if not idx:
            continue
        model = challenger if v == "challenger" else state.champion
        probs = _score(model, x[idx])
        for i, p in zip(idx, probs, strict=False):
            p = float(p)
            resp = PredictResponse(request_id=str(uuid.uuid4()), model_version=model.version, variant=v,
                                   probability=round(p, 6), decision=_decide(p, model.threshold),
                                   risk_band=risk_band(p), threshold=model.threshold)
            results[i] = resp
            if state.cache:
                state.cache.set(state.cache.key(model.version, x[i]),
                                resp.model_dump(exclude={"request_id", "cached"}))

    # Shadow: challenger считает тот же трафик, ответ клиенту не меняется — только метрики и логи
    shadow = None
    if challenger and mode == "shadow":
        shadow = _score(challenger, x)

    for i, r in enumerate(results):
        m.PREDICTIONS.labels(r.model_version, r.variant, r.decision).inc()
        m.SCORE.labels(r.model_version).observe(r.probability)
        extra = {"request_id": r.request_id, "client_id": items[i].client_id, "model_version": r.model_version,
                 "variant": r.variant, "probability": r.probability, "decision": r.decision, "cached": r.cached}
        if shadow is not None:
            sp = float(shadow[i])
            extra.update(shadow_version=challenger.version, shadow_probability=round(sp, 6))
            m.SHADOW_SCORE_DIFF.observe(abs(sp - r.probability))
            if _decide(sp, challenger.threshold) != r.decision:
                m.SHADOW_DISAGREEMENT.inc()
        if settings.log_features:
            extra["features"] = dict(zip(FEATURE_ORDER, x[i].tolist(), strict=False))
        pred_log.info("prediction", extra=extra)
    for f in m.MONITORED_FEATURES:
        for v in x[:, FEATURE_ORDER.index(f)]:
            m.FEATURE_VALUE.labels(f).observe(float(v))
    return results  # type: ignore[return-value]


@app.post("/v1/predict", response_model=PredictResponse, dependencies=[Depends(check_api_key)])
def predict(req: PredictRequest) -> PredictResponse:
    return _score_items([req])[0]


@app.post("/v1/predict/batch", response_model=list[PredictResponse], dependencies=[Depends(check_api_key)])
def predict_batch(req: BatchRequest) -> list[PredictResponse]:
    if len(req.items) > settings.max_batch:
        raise HTTPException(413, f"batch size {len(req.items)} > MAX_BATCH={settings.max_batch}")
    return _score_items(req.items)


@app.get("/v1/model")
def model_info() -> dict:
    return {
        "service_version": __version__,
        "environment": settings.environment,
        "champion": state.champion.info() if state.champion else None,
        "challenger": state.challenger.info() if state.challenger else None,
        "challenger_mode": settings.challenger_mode,
        "ab_weight": settings.ab_weight,
        "cache_enabled": bool(state.cache and state.cache.enabled),
        "features": FEATURE_ORDER,
    }


@app.get("/health/live")
def live() -> dict:
    return {"status": "alive"}


@app.get("/health/ready")
def ready() -> Response:
    try:
        probe = np.zeros((1, len(FEATURE_ORDER)), dtype=np.float32)
        probe[0, FEATURE_ORDER.index("SEX")] = 1
        probe[0, FEATURE_ORDER.index("AGE")] = 30
        p = state.champion.predict_proba(probe)[0]
        ok = bool(np.isfinite(p))
    except Exception:  # noqa: BLE001
        ok = False
    return JSONResponse({"status": "ready" if ok else "not ready"}, status_code=200 if ok else 503)


@app.get("/metrics")
def metrics() -> Response:
    data, ctype = m.render()
    return Response(content=data, media_type=ctype)
