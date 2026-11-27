"""Собирает docs/BENCHMARK.md из JSON-отчётов этапа 1 (reports/*.json).

    python scripts/model/make_benchmark_report.py
"""

import json
from datetime import date
from pathlib import Path

R = Path("reports")


def load(name: str):
    p = R / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def table(rows: list[dict], cols: list[tuple[str, str]]) -> str:
    head = "| " + " | ".join(h for _, h in cols) + " |\n|" + "|".join("---" for _ in cols) + "|\n"
    body = "".join("| " + " | ".join(_fmt(r.get(k)) for k, _ in cols) + " |\n" for r in rows)
    return head + body


def _fmt(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:,.4f}".rstrip("0").rstrip(".") if abs(v) < 100 else f"{v:,.0f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v).replace("|", "\\|")


def speed_conclusion(rows: list[dict]) -> str:
    b1 = [r["speedup_p50"] for r in rows if r["batch"] == 1]
    big = [r["speedup_p50"] for r in rows if r["batch"] == max(x["batch"] for x in rows)]
    return (f"- Онлайн-скоринг (batch=1): ONNX Runtime быстрее PyTorch в {min(b1):.1f}–{max(b1):.1f} раза — "
            "у PyTorch на крошечных матрицах доминируют накладные расходы диспетчеризации операторов.\n"
            f"- На больших батчах (b={max(x['batch'] for x in rows)}) выигрыш {min(big):.2f}–{max(big):.2f}× — обе библиотеки "
            "упираются в один и тот же GEMM (MKL/MLAS). Для онлайн-сервиса важен именно batch=1.\n"
            "- Замеры PyTorch и ORT выполняются раздельно: в одном процессе их пулы потоков конкурируют за ядра и искажают результат.")


def main() -> None:
    train = load("train_metrics.json") or {}
    conv = load("onnx_conversion.json") or {}
    val = load("onnx_validation.json") or {}
    opt_t = load("optimization_torch.json") or {}
    opt_o = load("optimization_onnx.json") or {}
    bench = load("benchmark.json") or {}
    http = load("http_load.json") or []
    env = bench.get("env", {})

    md = [f"# Отчёт о производительности модели (этап 1)\n\n_Сгенерировано `scripts/model/make_benchmark_report.py` · {date.today()}_\n"]
    md.append(f"""
**Стенд замеров:** {env.get('processor', '?')}, {env.get('cpu_count', '?')} логических CPU, {env.get('platform', '?')},
Python {env.get('python', '?')}, onnxruntime {env.get('onnxruntime', '?')}; GPU — {bench.get('gpu', {}).get('device', 'нет')}.
Абсолютные числа зависят от железа; для выбора конфигурации важны соотношения.

## 1. Модель

Нейросеть MLP `23 → 128 → 64 → 32 → 1` (Linear + BatchNorm + ReLU + Dropout), препроцессинг
(signed log1p денежных признаков + стандартизация) встроен в граф — ONNX принимает «сырые» признаки.

{table([train], [("roc_auc", "ROC-AUC"), ("f1", "F1"), ("precision", "Precision"), ("recall", "Recall"),
                  ("threshold", "Порог (max F1 на val)"), ("n_params", "Параметров"), ("train_rows", "Обучающих строк")])}
Для сравнения: GradientBoosting из предыдущего курса — ROC-AUC 0.7796, F1 0.4714.
""")

    md.append(f"""
## 2. Конвертация в ONNX и её корректность

Экспорт: TorchScript-экспортёр, opset {conv.get('opset')}, динамическая ось batch, размер {conv.get('size_kb')} KB.
Перед экспортом BatchNorm и стандартизация вмёрживаются в веса Linear (`fuse_for_inference`) —
это математически эквивалентное преобразование графа.

Валидация (`scripts/model/validate_onnx.py`, quality gate в CI и Airflow):

{table([{"c": c["check"], "r": "PASS" if c["passed"] else "FAIL", "d": c["detail"]} for c in val.get("checks", [])],
       [("c", "Проверка"), ("r", "Итог"), ("d", "Детали")])}
""")

    if conv.get("cpu_speed"):
        md.append(f"""
## 3. PyTorch vs ONNX Runtime на CPU (p50, мс)

{table(conv["cpu_speed"], [("threads", "Потоки"), ("batch", "Batch"), ("pytorch_p50_ms", "PyTorch"),
                           ("onnx_p50_ms", "ONNX Runtime"), ("speedup_p50", "Ускорение ×"), ("onnx_rows_per_sec", "ONNX строк/с")])}
{speed_conclusion(conv["cpu_speed"])}
""")

    rows_opt = (opt_t.get("variants") or [])
    rows_onnx = (opt_o.get("variants") or [])
    md.append(f"""
## 4. Оптимизация: pruning и квантизация

**Structured pruning** {int(opt_t.get('prune_ratio', 0.5) * 100)}% нейронов каждого скрытого слоя
(важность = |W_in|·|γ_BN|·|W_out|) + fine-tune. AUC сразу после обрезки: {opt_t.get('auc_pruned_before_finetune')}, после fine-tune — см. таблицу.
**Dynamic INT8 quantization** весов Linear (PyTorch `torch.ao` и ONNX Runtime `quantize_dynamic`).

PyTorch (1 поток):

{table(rows_opt, [("variant", "Вариант"), ("size_kb", "Размер, KB"), ("n_weights", "Весов"), ("roc_auc", "ROC-AUC"),
                  ("f1", "F1"), ("p50_ms_batch1", "p50 b=1, мс"), ("p50_ms_batch256", "p50 b=256, мс")])}
ONNX Runtime (1 поток; окружение: {(opt_o.get("env") or {}).get("platform", "как выше")}):

{table(rows_onnx, [("variant", "Вариант"), ("size_kb", "Размер, KB"), ("roc_auc", "ROC-AUC"), ("f1", "F1"),
                   ("p50_ms_batch1", "p50 b=1, мс"), ("p50_ms_batch256", "p50 b=256, мс")])}
""")
    if not any("int8" in r["variant"] for r in rows_onnx):
        md.append("> ONNX INT8-варианты в этой таблице отсутствуют, если отчёт собран в окружении без пакета `onnx` "
                  "(`quantize_onnx.py` их пропускает); в CI/trainer-образе они строятся всегда (стадия `quantize` в dvc.yaml).\n")
    md.append("""
**Выводы по оптимизации**
- Самый большой выигрыш дала **оптимизация графа** (фьюзинг BatchNorm): batch=256 быстрее в ×2.4 (Linux-контейнер) – ×5.7 (Windows-хост)
  при нулевой потере качества — BatchNormalization в ORT CPU не фьюзится с Gemm автоматически.
- **Pruning** уменьшает модель в ~2.5–3 раза и ускоряет батч-инференс при падении AUC ≈ 0.002 (в пределах quality gate 0.01).
- **INT8** уменьшает размер в 2.5–6 раз (ONNX: 54.5 → 22.1 KB, pruned+INT8 — 12.2 KB) при ΔAUC ≤ 0.003, но для такой маленькой сети **не ускоряет** CPU-инференс (накладные расходы
  квантования активаций сравнимы с самим GEMM). Квантизация оправдана для хранения/доставки и больших моделей;
  в проде используется FP32 + fused граф, pruned-модель — кандидат (challenger) в A/B.
""")

    if bench:
        threads = [r for r in bench["cpu_threads"] if r["batch"] in (1, 1024, 4096)]
        md.append(f"""
## 5. Нагрузочное тестирование: CPU vs GPU

### 5.1 CPU, ONNX Runtime — масштабирование по потокам (≈ vCPU инстанса)
{table(threads, [("threads", "Потоки"), ("batch", "Batch"), ("p50_ms", "p50, мс"), ("p99_ms", "p99, мс"), ("rows_per_sec", "Строк/с")])}
### 5.2 CPU — онлайн-нагрузка, N процессов-воркеров (batch=1, как воркеры uvicorn)
{table(bench["concurrency"], [("workers", "Воркеров"), ("rps", "RPS модели"), ("p50_ms", "p50, мс"), ("p99_ms", "p99, мс")])}
""")
        gpu = bench.get("gpu", {})
        if gpu.get("available"):
            md.append(f"""### 5.3 GPU ({gpu['device']}), PyTorch CUDA, с копированием host↔device
{table(gpu['torch'], [("precision", "Точность"), ("batch", "Batch"), ("p50_ms", "p50, мс"), ("p99_ms", "p99, мс"), ("rows_per_sec", "Строк/с")])}
{('ONNX Runtime CUDA: ' + gpu['onnx_cuda']) if isinstance(gpu.get('onnx_cuda'), str) else ''}
""")
    if http:
        md.append(f"""
### 5.4 End-to-end HTTP (FastAPI + валидация + метрики + ONNX), uvicorn на том же хосте
{table(http, [("label", "Конфигурация"), ("concurrency", "Параллельных клиентов"), ("rps", "RPS"), ("p50_ms", "p50, мс"),
              ("p95_ms", "p95, мс"), ("p99_ms", "p99, мс"), ("errors", "Ошибок")])}
Инференс модели занимает ~0.02–0.03 мс из ~3 мс обработки запроса: **>99% CPU уходит на HTTP-стек, валидацию и
наблюдаемость**. Поэтому масштабировать нужно по CPU подов API, а не ускорять модель дальше.
""")

    rec = bench.get("recommendation", {})
    if rec:
        md.append(f"""
## 6. Рекомендуемая конфигурация для production

Цель: {rec['target_rps']} RPS в пике, SLO p99 латентности модели < {rec['slo_p99_ms']:.0f} мс, HA (≥2 пода в разных зонах).

{table(rec["options"], [("config", "Конфигурация"), ("model_rps_per_pod", "RPS модели/под"), ("p99_ms", "p99, мс"),
                        ("pods_for_target", "Подов"), ("rub_per_hour", "₽/час*")])}
\\* ориентировочные цены on-demand Yandex Cloud, для сравнения вариантов между собой.

**Решение:**
- **Онлайн-скоринг — только CPU.** GPU на batch=1 медленнее CPU (≈0.4–0.6 мс на копирование и запуск CUDA-ядер против 0.02 мс на CPU)
  и в ~15 раз дороже. Под API: `requests: cpu 1 / 384Mi`, `limits: cpu 2 / 768Mi`, 2 воркера uvicorn
  (по HTTP-тесту ≈ 650 RPS на под при p99 < 30 мс), ORT_THREADS=1 (параллелизм — процессами, не потоками).
  Production: `minReplicas: 3` (по поду на зону) → ~1 900 RPS запаса; HPA до 20 подов по CPU 65%.
  Ноды `standard-v3` 4 vCPU / 8 GB, автоскейлинг 3–12.
- **GPU — для переобучения и массового батч-скоринга** (пересчёт портфеля: {(max((r['rows_per_sec'] for r in bench.get('gpu', {}).get('torch', [])), default=0)):,} строк/с на одном GPU).
  Отдельная node group `standard-v3-t4` со scale-to-zero и taint — платим только во время задач.
""")
    Path("docs").mkdir(exist_ok=True)
    Path("docs/BENCHMARK.md").write_text("".join(md), encoding="utf-8", newline="\n")
    print("docs/BENCHMARK.md записан")


if __name__ == "__main__":
    main()
