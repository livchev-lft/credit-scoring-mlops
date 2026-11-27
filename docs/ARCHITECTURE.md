# Архитектура платформы кредитного скоринга

## 1. Общая схема

```mermaid
flowchart LR
  subgraph Clients[Клиенты]
    FO[Фронт-офис / CRM]
    UI[Web UI]
  end

  subgraph YC[Yandex Cloud · VPC 3 зоны]
    NLB[Network Load Balancer]
    subgraph K8s[Managed Kubernetes · Calico · KMS]
      ING[ingress-nginx / Istio gateway]
      subgraph App[ns credit-scoring-production]
        FE[frontend<br/>nginx]
        API[credit-scoring-api<br/>FastAPI + ONNX Runtime<br/>HPA 3..20]
        DM[CronJob<br/>drift-monitor]
      end
      subgraph Mon[ns monitoring]
        PROM[Prometheus HA]
        AM[Alertmanager]
        GR[Grafana]
        LOKI[Loki]
        PT[Promtail]
        PG[Pushgateway]
      end
      subgraph ML[ns ml-training]
        AF[Airflow]
        TR[trainer pods<br/>GPU node group 0..2]
      end
      AR[Argo Rollouts]
    end
    REDIS[(Managed Redis<br/>кеш предсказаний)]
    S3[(Object Storage<br/>DVC · MLflow · модели · отчёты · Loki · tfstate)]
    CR[(Container Registry)]
  end

  GH[GitHub Actions] -->|build · scan · push| CR
  GH -->|kustomize apply / canary| K8s
  FO & UI --> NLB --> ING
  ING --> FE
  ING -->|/api| API
  API <--> REDIS
  API -.->|/metrics| PROM
  API -.->|JSON logs| PT --> LOKI
  DM -->|читает логи предсказаний| LOKI
  DM -->|drift-метрики| PG --> PROM
  DM -->|HTML-отчёт| S3
  PROM --> AM -->|Telegram / webhook rollback| GH
  PROM & LOKI --> GR
  AF -->|KubernetesPodOperator| TR
  TR <-->|dvc pull/push| S3
  TR -->|PR c dvc.lock| GH
  AR -->|анализ метрик canary| PROM
```

## 2. Жизненный цикл модели

```mermaid
flowchart TD
  A[Сырые данные · DVC] --> B[prepare] --> C[train NN · PyTorch]
  C --> D[export ONNX<br/>BN fusion] --> E{validate_onnx<br/>эквивалентность, AUC}
  E -->|PASS| F[prune + INT8 quantize] --> G[dvc push · MLflow]
  E -->|FAIL| X[стоп]
  G --> H[PR: новый dvc.lock]
  H --> I[CI: тесты · security · build образа с моделью]
  I --> J[staging: shadow-режим]
  J --> K[production: canary 5→20→50→100%<br/>анализ Prometheus]
  K -->|метрики в норме| L[champion]
  K -->|ошибки/латентность/доля отказов| R[auto rollback]
  L --> M[мониторинг: Prometheus · Evidently]
  M -->|дрифт / новые данные / неделя| N[Airflow retraining] --> B
```

**Версия модели = тег образа.** Модель «запекается» в образ API (DVC-стадия Docker-сборки тянет ровно ту версию,
что в `dvc.lock`). Так релиз модели и кода проходит один и тот же путь (тесты, сканирование, canary, rollback),
а откат модели = откат Deployment. Это осознанный выбор для банка: воспроизводимость и аудит важнее скорости
выкатки (переобучение раз в неделю/по дрифту).

## 3. Ключевые решения

| Область | Решение | Почему |
|---|---|---|
| Модель | MLP с препроцессингом внутри графа | ONNX-артефакт самодостаточен: нет рассинхрона препроцессинга train/serve |
| Сервинг | ONNX Runtime (CPU), без PyTorch в образе | ×8 быстрее PyTorch на batch=1; образ API 401 МБ (с PyTorch был бы ~2 ГБ) |
| Оптимизация | BN-fusion (прод), pruning (challenger), INT8 (хранение) | Измерено в `docs/BENCHMARK.md`: для маленькой сети INT8 не ускоряет CPU |
| Ресурсы | CPU-поды 1–2 vCPU, 2 воркера uvicorn; GPU только для обучения | >99% времени запроса — HTTP-стек; GPU на batch=1 медленнее CPU |
| Масштабирование | HPA по CPU (65%) + cluster autoscaler node groups | Нагрузка CPU-bound и линейно масштабируется процессами |
| Отказоустойчивость | Региональный мастер, поды по 3 зонам (topologySpread), PDB, maxUnavailable=0 | Потеря зоны не останавливает скоринг |
| Конфигурация | ConfigMap из kustomize `configMapGenerator` (хэш в имени) | Изменение конфига = автоматический rolling update |
| Секреты | GitHub Secrets → `secretGenerator` в CI; etcd шифруется KMS | Секретов нет в git и в слоях образов (BuildKit secrets) |
| Сеть | default-deny NetworkPolicy, SG только 443/80 снаружи, API мастера — из CIDR VPN/CI | Zero-trust внутри кластера |
| Релизы | Rolling update (staging), canary Argo Rollouts + Istio (prod), blue-green — альтернатива | Прогрессивная доставка с автоматическим rollback по SLO и бизнес-guardrail (доля отказов) |
| A/B | Sticky-хэш по `client_id` в API (10% на challenger) | Один клиент — одна модель; не нужен отдельный сервис |
| Shadow | Challenger считает тот же запрос, ответ не меняется | Безрисковая проверка новой модели на реальном трафике |
| Кеш | Managed Redis, ключ = версия модели + хэш признаков, LRU | Повторные запросы фронта/ретраи; деградация без кеша, а не отказ |
| Логи | JSON в stdout → Promtail → Loki (S3) | Дешёвое хранение; логи предсказаний — источник данных для дрифта |
| Дрифт | Evidently + статтесты, метрики в Pushgateway, HTML в S3 | Алертинг и дашборды в общем стеке Prometheus/Grafana |
| Переобучение | Airflow: расписание + дрифт + новые данные → PR | Human-in-the-loop для изменения кредитной политики (model risk) |

## 4. Структура IaC

```
infrastructure/
├── bootstrap/          # бакет tfstate + SA Terraform (локальный state, один раз)
├── modules/
│   ├── network/        # VPC, подсети ×3 зоны, NAT, security groups
│   ├── kubernetes/     # кластер (zonal/regional), KMS, IAM, node groups CPU и GPU
│   ├── storage/        # Object Storage (SSE-KMS, versioning, lifecycle), Container Registry, Managed Redis
│   ├── k8s-addons/     # ingress-nginx, cert-manager, Istio, Argo Rollouts, Seldon (опц.), NVIDIA plugin
│   └── monitoring/     # kube-prometheus-stack, Loki, Promtail, Pushgateway, дашборды
├── stack/              # композиция модулей
└── environments/
    ├── staging/        # zonal master, 2 vCPU ноды (preemptible), без GPU, Seldon
    └── production/     # regional master, 4 vCPU ноды 3..12, GPU T4 0..2, Redis HA
```
Remote state: S3-бэкенд Yandex Object Storage (`use_lockfile` — блокировка без DynamoDB/YDB), versioning и SSE-KMS бакета.

## 5. Наблюдаемость

| Сигнал | Источник | Где смотреть | Алерты |
|---|---|---|---|
| RED-метрики API | `/metrics` (prometheus_client, multiprocess) | Grafana *API & SLO* | ApiDown, ApiHighErrorRate, ApiHighLatencyP95, ApiNoTraffic |
| Модель онлайн | `model_predictions_total`, `model_prediction_score`, `model_input_feature_value` | *Модель и дрифт* | PredictionScoreShift, RejectRateAnomaly, InputValidationErrorsSpike |
| A/B, shadow | `variant`, `shadow_*` | *Модель и дрифт* | ShadowModelDisagreement |
| Data/prediction drift | drift-monitor → Pushgateway | *Модель и дрифт* | DataDriftDetected, PredictionDriftDetected, DriftMonitorStale |
| Concept drift | AUC на размеченных (лаг меток) | *Модель и дрифт* | ModelPerformanceDecay |
| Инфраструктура | node-exporter, kube-state-metrics, ingress | *Инфраструктура* + стандартные дашборды | PodCrashLooping, HpaMaxedOut, NodeHighCpu, NodeDiskFilling, … |
| Логи | Loki | *Логи (Loki)* | ApiErrorLogsSpike, UnhandledExceptions, ModelLoadFailure |

Маршрутизация: critical → Telegram дежурного + webhook авто-отката; warning → канал команды. Реакция — `docs/RUNBOOK.md`.
