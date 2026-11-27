# Промышленное развёртывание кредитной скоринговой системы с полным MLOps-циклом

Итоговый проект по дисциплине «Автоматизация процессов доставки и развертывания моделей машинного обучения».
Продолжение проекта `credit-card-ml-deployment` (датасет [Default of Credit Card Clients, UCI](https://archive.ics.uci.edu/dataset/350/default+of+credit+card+clients),
таргет — дефолт по кредитной карте в следующем месяце).

**Облако:** Yandex Cloud · **Оркестрация:** Managed Kubernetes · **CI/CD:** GitHub Actions · **IaC:** Terraform

| Документ | Содержание |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Схема системы, жизненный цикл модели, ключевые решения и их обоснование |
| [docs/BENCHMARK.md](docs/BENCHMARK.md) | ONNX vs PyTorch, pruning/квантизация, CPU/GPU, HTTP-нагрузка, выбор конфигурации |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | Реагирование на каждый алерт |

## Результаты в цифрах (измерено, см. docs/BENCHMARK.md)

| | |
|---|---|
| Модель | MLP 23→128→64→32→1, **ROC-AUC 0.783, F1 0.554** (GradientBoosting прошлого курса: 0.780 / 0.471) |
| ONNX-конвертация | max \|p_torch − p_onnx\| = 5·10⁻⁷, 100% совпадение решений, 10/10 проверок валидации |
| Инференс batch=1 | ONNX Runtime **0.015 мс** против 0.13 мс PyTorch (**×8.5**); на batch=1024 — паритет |
| Оптимизация графа | BN-fusion в ONNX: batch=256 **×5.7 (Windows) / ×2.4 (Linux)** без потери качества |
| Pruning 50% | весов 13 216 → 4 048 (×3.3), размер ×2.5 меньше, ΔAUC −0.002 |
| INT8 (ONNX Runtime) | размер 54.5 → 22.1 KB, ΔAUC −0.0002; pruned+INT8 — 12.2 KB (×4.5), ΔAUC −0.003; на этой сети CPU **не ускоряет** — вывод в отчёте |
| API end-to-end | ~650–700 RPS на под из 2 воркеров (p99 28 мс при 16 параллельных клиентах); модель < 1% времени запроса |
| Дрифт | без сдвига: 0% признаков; синтетический сдвиг: 57% признаков, PSI 0.135, AUC 0.783→0.735 → переобучение |

## Структура репозитория

```
├── src/credit_scoring/        # пакет: schema, data, model (NN), train, drift, retrain
├── api/                       # backend: FastAPI + ONNX Runtime, A/B, shadow, Redis-кеш, метрики, JSON-логи
├── frontend/                  # SPA (HTML/JS) за nginx
├── scripts/
│   ├── model/                 # этап 1: onnx_conversion, validate_onnx, prune, quantize_onnx, benchmark, отчёт
│   ├── load_test/             # HTTP-нагрузка (asyncio/httpx) и locust-сценарий
│   ├── monitoring/            # drift_monitor (Evidently), генератор PrometheusRule
│   └── deploy/                # smoke-тесты, проверка SLO, blue-green, rollback
├── airflow/dags/              # DAG'и: drift_check, new_data, retraining
├── infrastructure/            # Terraform: modules/{network,kubernetes,storage,k8s-addons,monitoring}, stack, environments
├── deployment/
│   ├── docker/                # многостадийные Dockerfile: api (с DVC), frontend, trainer (CPU/GPU)
│   ├── kubernetes/            # kustomize base + overlays staging/production, strategies (canary, blue-green)
│   └── seldon/                # (опц.) SeldonDeployment: A/B + shadow
├── monitoring/                # Prometheus (alerts), Alertmanager, Grafana (dashboards-as-code), Loki, Promtail, helm values
├── .github/workflows/         # ci-cd, build-and-test, security-scan, deploy-staging, deploy-production, canary-release, rollback, terraform
├── dvc.yaml · params.yaml     # воспроизводимый пайплайн этапа 1
├── reports/                   # JSON-метрики всех замеров
└── docker-compose.yml         # локальный стенд всей системы
```

## Быстрый старт (локально)

Требования: Python 3.11, Docker (для полного стенда).

```bash
python -m venv .venv && . .venv/bin/activate          # Windows: .venv\Scripts\activate
make install                                          # torch CPU + requirements-dev.txt
dvc pull                                              # данные и модели из Object Storage
#   или без доступа к remote: положить UCI_Credit_Card.csv в data/raw/ и выполнить весь этап 1:
dvc repro                                             # prepare → train → export_onnx → validate → prune → quantize
make benchmark report                                 # нагрузочное тестирование + docs/BENCHMARK.md
make test                                             # 19 тестов: API, модель, фьюзинг, pruning, дрифт
docker compose up -d --build                          # API, UI, Redis, Prometheus, Grafana, Loki, Alertmanager
```
- UI: http://localhost:8080 · Swagger: http://localhost:8000/docs · Grafana: http://localhost:3000 (admin/admin) · Prometheus: http://localhost:9090
- Запрос: `curl -X POST localhost:8000/v1/predict -H 'Content-Type: application/json' -d @scripts/sample_request.json`
- Дрифт: `make drift` (на `current.csv`), или с синтетическим сдвигом:
  `python -m credit_scoring.data --drift 0.5 --out /tmp/d && python scripts/monitoring/drift_monitor.py --current /tmp/d/current.csv`

## Этап 1. Подготовка модели

| Задача | Где | Как |
|---|---|---|
| NN-модель | `src/credit_scoring/model.py`, `train.py` | MLP + BatchNorm + Dropout, препроцессинг в графе, BCE с `pos_weight`, early stopping по val AUC, порог по max F1 |
| Конвертация ONNX | `scripts/model/onnx_conversion.py` | opset 17, динамический batch, BN-fusion; сравнение скорости PyTorch vs ORT на 1/4 потоках |
| Валидация конвертации | `scripts/model/validate_onnx.py` | checker, сигнатуры, max-abs-diff, совпадение классов, AUC, граничные входы; exit≠0 → блок в CI/Airflow |
| Pruning | `scripts/model/prune.py` | structured pruning 50% нейронов + fine-tune (реальное уменьшение матриц) |
| Quantization | `prune.py` (torch), `quantize_onnx.py` (ORT) | dynamic INT8, per-channel |
| Бенчмарк CPU/GPU | `scripts/model/benchmark.py`, `scripts/load_test/` | потоки 1–8, воркеры-процессы, GPU fp32/fp16 до batch 65 536, HTTP end-to-end; расчёт подов и стоимости |
| Отчёт | `docs/BENCHMARK.md` | генерируется из `reports/*.json` |

Итог по конфигурации: **онлайн-скоринг на CPU** (2 vCPU-поды, 2 воркера, HPA 3–20), **GPU — только для обучения и батч-скоринга**
(node group со scale-to-zero). Обоснование с цифрами — в отчёте.

## Этап 2. Cloud Infrastructure as Code (Yandex Cloud)

- **Модули:** `network` (VPC, 3 подсети, NAT, 4 security groups), `kubernetes` (кластер, KMS-шифрование секретов, Calico,
  минимальные IAM-роли, CPU и GPU node groups с автоскейлингом, taint на GPU, логирование мастера/аудит),
  `storage` (бакеты DVC/MLflow/models/drift/Loki с SSE-KMS, версионированием и lifecycle; Container Registry; Managed Redis с TLS),
  `monitoring` (Helm: kube-prometheus-stack, Loki, Promtail, Pushgateway + дашборды из репозитория),
  `k8s-addons` (ingress-nginx, cert-manager, Istio, Argo Rollouts, Seldon, NVIDIA device plugin).
- **Remote state** в Object Storage: `infrastructure/bootstrap` создаёт бакет (versioning + KMS), окружения используют
  S3-бэкенд с `use_lockfile`.
- **Безопасность:** ноды без публичных IP; API мастера доступен только из `master_allowed_cidrs` (валидация не даёт оставить пустым);
  снаружи открыты только 80/443 и NodePort для NLB; Redis — только из подсетей кластера; бакеты без анонимного доступа;
  Terraform-SA с точечными admin-ролями вместо `editor`; секреты — через `TF_VAR_*` из GitHub Secrets, `sensitive = true`.

```bash
cd infrastructure/bootstrap && terraform init && terraform apply -var cloud_id=... -var folder_id=...
cd ../environments/staging && cp terraform.tfvars.example terraform.tfvars
export AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=...   # ключ из outputs bootstrap
export TF_VAR_redis_password=... TF_VAR_grafana_admin_password=...
terraform init && terraform apply -target=module.stack.module.kubernetes   # 1) кластер
terraform apply                                                             # 2) helm-релизы (провайдеры знают endpoint)
```

## Этап 3. Контейнеризация и Kubernetes

- **Образы** (`deployment/docker/`), все многостадийные, non-root, без компиляторов/git в рантайме:
  - `Dockerfile.api` — `deps` (venv) → `models-dvc` (**`dvc pull` модели по `dvc.lock`**, S3-ключи через BuildKit secrets — не попадают в слои)
    / `models-local` → `runtime` (только ONNX Runtime, без PyTorch; **401 МБ**). HEALTHCHECK, read-only FS.
  - `Dockerfile.frontend` — предсжатие ассетов → `nginx-unprivileged`, CSP и security-заголовки.
  - `Dockerfile.trainer` — PyTorch CPU или CUDA (`--build-arg TORCH_VARIANT=cu121`), DVC, Evidently; для Airflow и CronJob.
- **Манифесты** (`deployment/kubernetes/`, kustomize):
  - Deployment API: `RollingUpdate maxSurge 25% / maxUnavailable 0`, startup/readiness/liveness-пробы, preStop-drain,
    topologySpread по зонам, securityContext (restricted), ресурсы по бенчмарку; HPA (CPU+memory, поведение scale up/down); PDB.
  - ConfigMap через `configMapGenerator` (хэш → rolling update при изменении), Secret через `secretGenerator` из CI.
  - Service, Ingress (TLS cert-manager, rate limit, `/api` → backend), ServiceMonitor, PrometheusRule.
  - NetworkPolicy: default-deny + точечные разрешения (ingress → api/frontend, monitoring → /metrics, api → Redis, DNS).
  - CronJob дрифт-монитора. Overlays: staging (2 реплики, shadow), production (HPA 3–20, A/B 10%).

## Этап 4. CI/CD (GitHub Actions)

`ci-cd.yml` оркестрирует переиспользуемые workflow: **build → test → security → deploy (staging → production) → monitor**.

| Workflow | Что делает |
|---|---|
| `build-and-test.yml` | ruff, yamllint, hadolint; pytest; **quality gate модели** (validate_onnx, сравнение с оптимизированной); kubeconform манифестов; promtool правил; сборка 3 образов (buildx cache, SBOM, provenance), подпись cosign |
| `security-scan.yml` | gitleaks, Bandit (SAST), pip-audit, Trivy config + Checkov (Terraform/K8s/Dockerfile), Trivy образов (блокирующий для API); SARIF в Security tab; еженедельно по расписанию |
| `deploy-staging.yml` | секреты из GitHub Secrets → kustomize → rolling update → smoke-тесты → 60-сек locust; откат при сбое |
| `deploy-production.yml` → `canary-release.yml` | ручной approve (Environment), **canary Argo Rollouts + Istio 5→20→50→100%** с AnalysisTemplate (success rate, p95, сдвиг доли отказов) — **автоматический rollback** |
| `ci-cd.yml / monitor` | 15 минут проверка SLO по Prometheus после релиза → авто-rollback и уведомление |
| `rollback.yml` | ручной или по `repository_dispatch` из Alertmanager |
| `terraform.yml` | fmt/validate/tflint, plan в комментарий PR, apply после merge с approve |

**Blue-Green** — альтернатива canary: `deployment/kubernetes/strategies/blue-green-istio.yaml` + `scripts/deploy/blue_green.sh`
(деплой неактивного цвета, smoke-тесты через заголовок `x-target-color`, переключение весов, авто-откат по SLO).

Необходимые секреты репозитория: `YC_SA_KEY_JSON`, `YC_TF_SA_KEY_JSON`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `API_KEY`, `REDIS_URL`,
`REDIS_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`, `TF_STATE_ACCESS_KEY`, `TF_STATE_SECRET_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`;
переменные: `YC_REGISTRY_ID`, `YC_CLOUD_ID`, `YC_FOLDER_ID`, `MASTER_ALLOWED_CIDRS`.

## Этап 5. Мониторинг и observability

- **Prometheus:** метрики приложения (RED, латентность инференса, решения по версиям/группам A/B, распределение скоров
  и входных признаков, кеш, shadow-расхождение) + инфраструктура (node-exporter, kube-state-metrics, ingress, Argo).
- **Grafana:** 4 дашборда как код (`monitoring/grafana/build_dashboards.py`): *API & SLO*, *Модель и дрифт*, *Инфраструктура*, *Логи (Loki)*.
- **Логи:** JSON в stdout → Promtail → **Loki** (S3, retention 30 д); логи предсказаний — отдельный логгер, используются дрифт-монитором.
- **Алертинг:** 18 правил Prometheus + 3 правила Loki; маршрутизация Alertmanager (Telegram, webhook авто-отката, inhibit);
  у каждого алерта `runbook_url` → **[docs/RUNBOOK.md](docs/RUNBOOK.md)**.

## Этап 6. Мониторинг дрифта и управление моделями

- **Evidently AI** (`scripts/monitoring/drift_monitor.py`): DataDriftPreset → HTML-отчёт в S3; параллельно — собственные
  статтесты (`src/credit_scoring/drift.py`, те же методы, что у Evidently: KS/χ² на малых выборках, Wasserstein/PSI на больших)
  с единой шкалой «больше = сильнее дрифт» для Grafana и алертов.
- **Prediction drift** (PSI скоров), **concept drift / performance decay** (ROC-AUC/F1 на размеченных заявках с лагом меток).
- Источник текущих данных — логи предсказаний из Loki за окно; метрики → Pushgateway → дашборд и алерты.
- **Управление версиями:** DVC (`dvc.lock`) + MLflow (метрики/артефакты переобучений) + версия модели = тег образа и метка `model_info`.
- **A/B-тестирование:** в API — sticky по `client_id` (`CHALLENGER_MODE=ab`, `AB_WEIGHT`); метрики решений по `variant`.
- **Shadow deployment:** `CHALLENGER_MODE=shadow` — challenger считает тот же запрос, ответ клиенту не меняется; расхождения в метриках и логах.
- **Seldon Core (опц.):** `deployment/seldon/seldon-deployment.yaml` — ONNX через Triton, A/B 90/10 и shadow-предиктор.

## Этап 7. Переобучение и автоматизация

- **Airflow** (`airflow/dags/credit_scoring_retraining.py`):
  - `credit_scoring_drift_check` — ежечасно дрифт-монитор → при дрифте триггерит переобучение (триггер по дрифту);
  - `credit_scoring_new_data` — S3-сенсор новой выгрузки размеченных заявок (триггер по данным);
  - `credit_scoring_retraining` — еженедельно и по триггерам: `check_data_drift → retrain_model (GPU-под) → validate_new_model → deploy_canary_release | notify_rejected`.
- **Автоматическое тестирование новой модели** (`python -m credit_scoring.retrain train`): `dvc repro` с ONNX-валидацией,
  challenger vs champion на одной свежей выборке, quality gates (AUC ≥ 0.75, падение к чемпиону ≤ 0.01) → MLflow, Pushgateway.
  Одобренная модель публикуется **Pull Request'ом с новым `dvc.lock`** → CI → staging (shadow) → production canary.
  Проверено локально: полный цикл за 57 с, все гейты пройдены (`reports/retrain_result.json`).
- **Масштабирование:** HPA подов + cluster autoscaler node groups (CPU 3–12, GPU 0–2 scale-to-zero); **Redis-кеш** предсказаний;
  георепликация — поды и мастер распределены по трём зонам доступности `ru-central1` (региональный мастер в production).

## Ограничения и что проверено

- **Проверено локально:** обучение, ONNX-экспорт и валидация, pruning, INT8 (PyTorch и ONNX Runtime), бенчмарки CPU/GPU
  (RTX 3060 Ti), HTTP-нагрузка, 19 тестов, ruff, рендер обоих kustomize-overlay, полный цикл переобучения, синтаксис всех YAML.
- **Docker:** собраны все три образа (api 401 МБ, frontend 48 МБ, trainer 2.16 ГБ); контейнер API проходит smoke-тесты
  в read-only режиме от non-root, HEALTHCHECK healthy. `docker compose` поднят: UI → nginx → API, Redis-кеш (miss → hit),
  shadow-модель, Prometheus собирает метрики и загрузил все 18 правил.
- **Evidently 0.7.23** (в trainer-образе): HTML-отчёт строится; доля дрейфующих признаков совпадает со встроенными
  тестами (0.5652 на синтетическом сдвиге, 0.0 без сдвига).
- **Не проверено:** Terraform, Kubernetes в облаке и GitHub Actions требуют реального аккаунта — `terraform validate`,
  tflint, checkov и kubeconform выполняются в CI; облачные ресурсы не создавались.
- Доменные имена `*.example.ru`, ID каталога/реестра и chat_id Telegram — плейсхолдеры.
