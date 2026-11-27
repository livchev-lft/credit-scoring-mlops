# Runbook: реагирование на инциденты

Каждый алерт (`monitoring/prometheus/alerts.yml`, `monitoring/loki/rules`) ссылается на раздел этого документа.

**Общий порядок:** 1) подтвердить алерт в Alertmanager/Telegram (acknowledge) → 2) оценить влияние на клиентов
(дашборд *Credit Scoring · API & SLO*) → 3) стабилизировать (откат / масштабирование) → 4) найти причину →
5) постмортем для critical-инцидентов в течение 2 рабочих дней.

**Severity:** `critical` — влияет на выдачу решений, реакция ≤ 15 мин, дежурный MLOps; `warning` — деградация,
реакция в рабочее время; `info` — для анализа, без пейджинга.

**Быстрые команды**
```bash
NS=credit-scoring-production
kubectl -n $NS get pods -l app.kubernetes.io/name=credit-scoring-api -o wide
kubectl -n $NS logs deploy/credit-scoring-api --tail=200 | jq -c 'select(.level!="INFO")'
kubectl argo rollouts get rollout credit-scoring-api -n $NS          # статус canary
bash scripts/deploy/rollback.sh $NS                                   # откат на предыдущую ревизию
gh workflow run rollback.yml -f environment=production                # то же через CI
```
Loki: `{app="credit-scoring-api"} | json | level="ERROR"` · Grafana → *Credit Scoring · Логи (Loki)*.

---

## ApiDown
**Что:** ни один под API не отвечает. **Влияние:** скоринг полностью недоступен — заявки уходят в ручной разбор.
1. `kubectl get pods` — статусы. `CrashLoopBackOff` → логи прошлого контейнера: `kubectl logs <pod> --previous`.
2. Ошибка загрузки модели (`ONNX-модель не найдена`, `InvalidProtobuf`) → битый образ → **откат** (`rollback.sh`).
3. `Pending` → нет ресурсов: `kubectl describe pod` → проверить cluster autoscaler (`kubectl -n kube-system logs -l app=cluster-autoscaler`), лимиты квот облака.
4. Поды Running, но scrape не идёт → NetworkPolicy/ServiceMonitor: `kubectl -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090` → Targets.

## ApiHighErrorRate
**Что:** > 1% ответов 5xx на `/v1/predict` 5 минут.
1. Совпало с релизом? (аннотация «Смена модели» на дашборде, `kubectl argo rollouts get rollout`). Да → Argo уже должен был откатить; если нет — `rollback.sh`.
2. Логи: `{app="credit-scoring-api"} |= "unhandled error"` — стектрейсы.
3. Если ошибки только на части подов — `outlierDetection` Istio их исключит; удалить проблемный под: `kubectl delete pod <pod>`.
4. Алерт также запускает webhook авто-отката (`rollback-webhook` в Alertmanager).

## ApiHighLatency
**Что:** p95 > 100 мс 10 минут.
1. Панель «Инференс ONNX» — если время модели в норме (<1 мс), проблема в HTTP/CPU: смотреть CPU подов и HPA.
2. CPU throttling (поды упёрлись в limit) → HPA должен добавить поды; если `HpaMaxedOut` — см. ниже.
3. Если вырос инференс — проверить, не включился ли тяжёлый challenger (`CHALLENGER_MODE=shadow` удваивает работу модели).
4. Медленный Redis: `prediction_cache_total` и латентность Managed Redis в консоли облака; кеш можно отключить, убрав `REDIS_URL`.

## ApiNoTraffic
1. Проверить ingress: `kubectl -n ingress-nginx logs deploy/ingress-nginx-controller --tail=100`, панель Ingress RPS.
2. DNS/сертификат: `curl -v https://credit-scoring.example.ru/api/health/ready`, `kubectl get certificate -A`.
3. Если инфраструктура в порядке — связаться с командой фронт-офиса (возможно, плановое окно).

## InputValidationErrorsSpike
**Что:** > 5% запросов отклоняются с 422. Чаще всего — вызывающая система поменяла формат.
1. Loki: `{app="credit-scoring-api"} | json | event="validation error"` — какие поля и значения.
2. Не ослаблять валидацию «на горячую»: согласовать контракт с владельцем системы-источника.

## PredictionScoreShift
**Что:** средняя вероятность дефолта за час отличается от той же недели назад > 8 п.п.
1. Сравнить с дашбордом дрифта: есть ли data drift по признакам (`credit_scoring_feature_drift_score`).
2. Проверить изменения бизнес-процесса (новый канал привлечения, маркетинговая акция) — это может быть «легальный» сдвиг популяции.
3. Если сдвиг вызван релизом модели — откат и разбор на staging.

## RejectRateAnomaly
**Что:** доля отказов > 45% за час (норма 25–30%). **Критично для бизнеса.**
1. Сразу: совпадает ли с релизом/canary → откат (webhook делает это автоматически).
2. Нет релиза → data drift (п. DataDriftDetected) или проблема у источника данных (нули/дефолтные значения в полях — смотреть `model_input_feature_value`).
3. Сообщить риск-менеджменту: решения за период могут потребовать ручного пересмотра.

## DataDriftDetected
**Что:** Evidently/дрифт-монитор: > 30% признаков дрейфуют или PSI предсказаний > 0.1.
1. Открыть HTML-отчёт: `s3://<drift-bucket>/<дата>/drift_report.html` — какие признаки и насколько.
2. Airflow (`credit_scoring_drift_check`) уже запустил `credit_scoring_retraining` — проверить ход в UI Airflow.
3. Новая модель приходит Pull Request'ом с метриками; ревью ML-инженера: дрифт реальный или артефакт данных (сломанный ETL)? При артефакте — закрыть PR, чинить источник.

## ModelPerformanceDecay
**Что:** ROC-AUC на размеченных заявках последних 30 дней < 0.74 (concept drift).
1. Проверить, что метки корректны (выгрузка из DWH `labeled/last_30d.csv` свежая и полная).
2. Запустить переобучение вручную: Airflow → `credit_scoring_retraining` → Trigger с `{"trigger": "concept_drift"}`.
3. Если и переобученная модель не проходит гейт `min_auc` — эскалация ML-команде: нужен пересмотр признаков/архитектуры; временно ужесточить порог решения после согласования с риск-менеджментом.

## DriftMonitorStale
1. `kubectl -n $NS get cronjob drift-monitor; kubectl -n $NS get jobs --sort-by=.metadata.creationTimestamp | tail`.
2. Частые причины: Loki недоступен (NetworkPolicy `drift-monitor-egress`), истёк S3-ключ в `ml-jobs-secrets`.

## ShadowModelDisagreement
Информационный: challenger в shadow расходится с champion > 10% решений. Это вход для решения о промоуте модели —
обсудить на ревью моделей, сравнить с бизнес-метриками; само по себе не инцидент.

## PodCrashLooping
`kubectl describe pod <pod>` → `Last State` / `Reason`. `OOMKilled` → поднять memory limit в overlay; ошибка конфигурации → проверить ConfigMap/Secret последнего релиза и откатить.

## HpaMaxedOut
1. Подтвердить реальный рост трафика (Ingress RPS). Если атака/аномальный клиент — rate limit ingress (`limit-rps`) уже ограничивает IP; при необходимости — блок на уровне WAF.
2. Легитимная нагрузка → временно поднять `maxReplicas` (patch HPA) и проверить, что cluster autoscaler добавляет ноды (лимит `max` node group в Terraform).

## ContainerMemoryNearLimit
Проверить рост памяти во времени (утечка?) на панели «Память подов API». Рестарт подов по одному (`kubectl rollout restart`) как временная мера, задача на исследование.

## NodeHighCpu / NodeDiskFilling
CPU: проверить «шумных соседей» (`kubectl top pods -A --sort-by=cpu`). Диск: обычно образы/логи — `crictl rmi --prune` через node-shell или пересоздать ноду (`kubectl drain`, managed node group пересоздаст).

## RedisCacheUnavailable
Сервис продолжает работать без кеша (деградация производительности, не доступности). Проверить Managed Redis в консоли Yandex Cloud, секрет `REDIS_URL`, NetworkPolicy `api-egress-redis`.

## ApiErrorLogsSpike
Алерт по логам (Loki ruler). Сгруппировать ошибки: `sum by (event) (count_over_time({app="credit-scoring-api"} | json | level="ERROR" [15m]))`.
