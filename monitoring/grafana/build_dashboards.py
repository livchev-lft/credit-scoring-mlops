"""Генератор дашбордов Grafana (dashboards-as-code).

    python monitoring/grafana/build_dashboards.py

Пишет monitoring/grafana/dashboards/*.json — их подхватывает provisioning (docker-compose)
и ConfigMap с лейблом grafana_dashboard (Kubernetes, Terraform-модуль monitoring).
"""

import json
from pathlib import Path

OUT = Path(__file__).parent / "dashboards"
PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}


class Board:
    def __init__(self, uid: str, title: str, tags: list[str], variables: list[dict] | None = None):
        self.uid, self.title, self.tags = uid, title, tags
        self.panels: list[dict] = []
        self.y = 0
        self.row_x = 0
        self.row_h = 0
        self.variables = variables or []

    def _place(self, w: int, h: int) -> dict:
        if self.row_x + w > 24:
            self.y += self.row_h
            self.row_x, self.row_h = 0, 0
        pos = {"x": self.row_x, "y": self.y, "w": w, "h": h}
        self.row_x += w
        self.row_h = max(self.row_h, h)
        return pos

    def row(self, title: str) -> None:
        if self.row_x:
            self.y += self.row_h
        self.row_x, self.row_h = 0, 0
        self.panels.append({"type": "row", "title": title, "collapsed": False,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "id": len(self.panels) + 1})
        self.y += 1

    def add(self, ptype: str, title: str, targets: list[dict], w: int = 8, h: int = 8, unit: str | None = None,
            ds: dict = PROM, description: str = "", thresholds: list[tuple] | None = None, **extra) -> None:
        defaults: dict = {"unit": unit} if unit else {}
        if thresholds:
            defaults["thresholds"] = {"mode": "absolute",
                                      "steps": [{"color": c, "value": v} for v, c in thresholds]}
            defaults["color"] = {"mode": "thresholds"}
        panel = {
            "id": len(self.panels) + 1, "type": ptype, "title": title, "description": description,
            "datasource": ds, "gridPos": self._place(w, h),
            "targets": [{"refId": chr(65 + i), "datasource": ds, **t} for i, t in enumerate(targets)],
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {},
        }
        if ptype == "timeseries":
            panel["options"] = {"legend": {"displayMode": "list", "placement": "bottom"},
                                "tooltip": {"mode": "multi"}}
        panel.update(extra)
        self.panels.append(panel)

    def json(self) -> dict:
        return {
            "uid": self.uid, "title": self.title, "tags": self.tags, "schemaVersion": 39, "version": 1,
            "editable": True, "refresh": "30s", "time": {"from": "now-6h", "to": "now"},
            "timezone": "browser", "panels": self.panels,
            "templating": {"list": self.variables},
            "annotations": {"list": [{
                "name": "Деплои", "datasource": PROM, "enable": True, "iconColor": "blue",
                "expr": 'changes(model_info{role="champion"}[2m]) > 0', "titleFormat": "Смена модели",
            }]},
        }


def q(expr: str, legend: str = "", **kw) -> dict:
    return {"expr": expr, "legendFormat": legend, **kw}


def api_overview() -> Board:
    b = Board("cs-api", "Credit Scoring · API & SLO", ["credit-scoring", "api", "slo"])
    b.row("SLO")
    b.add("stat", "Доступность (24ч)", [q('1 - (sum(increase(http_requests_total{endpoint=~"/v1/predict.*",status=~"5.."}[24h])) '
                                          '/ clamp_min(sum(increase(http_requests_total{endpoint=~"/v1/predict.*"}[24h])), 1))')],
          w=6, h=5, unit="percentunit", thresholds=[(None, "red"), (0.99, "orange"), (0.999, "green")])
    b.add("stat", "RPS", [q('sum(rate(http_requests_total{endpoint=~"/v1/predict.*"}[2m]))')], w=6, h=5, unit="reqps")
    b.add("stat", "p95 латентности", [q('histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{endpoint="/v1/predict"}[5m])))')],
          w=6, h=5, unit="s", thresholds=[(None, "green"), (0.05, "orange"), (0.1, "red")])
    b.add("stat", "Доля 5xx", [q('sum(rate(http_requests_total{status=~"5.."}[5m])) / clamp_min(sum(rate(http_requests_total[5m])), 1e-9)')],
          w=6, h=5, unit="percentunit", thresholds=[(None, "green"), (0.005, "orange"), (0.01, "red")])
    b.row("Трафик и ошибки")
    b.add("timeseries", "Запросы по эндпоинтам и статусам", [q('sum by (endpoint, status) (rate(http_requests_total{endpoint!~"/metrics|/health.*"}[2m]))', "{{endpoint}} {{status}}")], w=12, unit="reqps")
    b.add("timeseries", "Ошибки валидации входа", [q("sum(rate(model_input_validation_errors_total[5m]))", "422/s")], w=12, unit="reqps")
    b.row("Латентность")
    b.add("timeseries", "HTTP латентность /v1/predict", [
        q(f'histogram_quantile({p}, sum by (le) (rate(http_request_duration_seconds_bucket{{endpoint="/v1/predict"}}[5m])))', f"p{int(p * 100)}")
        for p in (0.5, 0.95, 0.99)], w=12, unit="s")
    b.add("timeseries", "Инференс ONNX (чистое время модели)", [
        q('histogram_quantile(0.99, sum by (le, model_version) (rate(model_inference_duration_seconds_bucket[5m])))', "p99 {{model_version}}"),
        q('histogram_quantile(0.5, sum by (le, model_version) (rate(model_inference_duration_seconds_bucket[5m])))', "p50 {{model_version}}"),
    ], w=12, unit="s")
    b.row("Ресурсы и масштабирование")
    b.add("timeseries", "Реплики API (HPA)", [
        q('kube_horizontalpodautoscaler_status_current_replicas{horizontalpodautoscaler="credit-scoring-api"}', "текущие"),
        q('kube_horizontalpodautoscaler_spec_max_replicas{horizontalpodautoscaler="credit-scoring-api"}', "max"),
    ], w=8)
    b.add("timeseries", "CPU подов API", [q('sum by (pod) (rate(container_cpu_usage_seconds_total{container="api"}[2m]))', "{{pod}}")], w=8, unit="cores")
    b.add("timeseries", "Память подов API", [q('sum by (pod) (container_memory_working_set_bytes{container="api"})', "{{pod}}")], w=8, unit="bytes")
    b.add("timeseries", "Кеш Redis: hit ratio", [q('sum(rate(prediction_cache_total{result="hit"}[5m])) / clamp_min(sum(rate(prediction_cache_total[5m])), 1e-9)', "hit ratio")],
          w=12, unit="percentunit")
    b.add("timeseries", "Перезапуски контейнеров", [q('sum by (pod) (increase(kube_pod_container_status_restarts_total{namespace=~"credit-scoring-.*"}[15m]))', "{{pod}}")], w=12)
    return b


def model_monitoring() -> Board:
    b = Board("cs-model", "Credit Scoring · Модель и дрифт", ["credit-scoring", "model", "drift"])
    b.row("Решения модели")
    b.add("stat", "Доля отказов (1ч)", [q('sum(rate(model_predictions_total{decision="reject"}[1h])) / clamp_min(sum(rate(model_predictions_total[1h])), 1e-9)')],
          w=6, h=5, unit="percentunit", thresholds=[(None, "green"), (0.35, "orange"), (0.45, "red")])
    b.add("stat", "Средняя вероятность дефолта (1ч)", [q("sum(rate(model_prediction_score_sum[1h])) / clamp_min(sum(rate(model_prediction_score_count[1h])), 1e-9)")],
          w=6, h=5, unit="percentunit")
    b.add("stat", "Δ среднего скора к прошлой неделе", [q("(sum(rate(model_prediction_score_sum[1h])) / sum(rate(model_prediction_score_count[1h]))) - "
                                                        "(sum(rate(model_prediction_score_sum[1h] offset 7d)) / sum(rate(model_prediction_score_count[1h] offset 7d)))")],
          w=6, h=5, unit="percentunit", thresholds=[(None, "green"), (0.05, "orange"), (0.08, "red")])
    b.add("stat", "Champion", [q("model_info", "{{role}}: {{model_version}} ({{sha256}})", instant=True)], w=6, h=5,
          options={"textMode": "name", "reduceOptions": {"calcs": ["lastNotNull"]}})
    b.add("timeseries", "Решения по версиям и группам A/B", [q("sum by (model_version, variant, decision) (rate(model_predictions_total[5m]))", "{{variant}} {{model_version}} {{decision}}")],
          w=12, unit="reqps")
    b.add("heatmap", "Распределение вероятности дефолта", [q("sum by (le) (increase(model_prediction_score_bucket[10m]))", "{{le}}", format="heatmap")],
          w=12, options={"calculate": False, "yAxis": {"unit": "percentunit"}})
    b.row("A/B и shadow")
    b.add("timeseries", "Доля отказов: champion vs challenger", [
        q('sum by (variant) (rate(model_predictions_total{decision="reject"}[30m])) / sum by (variant) (rate(model_predictions_total[30m]))', "{{variant}}")],
          w=12, unit="percentunit")
    b.add("timeseries", "Shadow: расхождение решений и |Δp|", [
        q("sum(rate(shadow_decision_disagreement_total[30m])) / clamp_min(sum(rate(model_predictions_total[30m])), 1e-9)", "доля несовпавших решений"),
        q("histogram_quantile(0.9, sum by (le) (rate(shadow_score_abs_diff_bucket[30m])))", "p90 |p_champion − p_shadow|"),
    ], w=12, unit="percentunit")
    b.row("Data drift (Evidently, дрифт-монитор)")
    b.add("stat", "Доля дрейфующих признаков", [q("max(credit_scoring_data_drift_share)")], w=6, h=5, unit="percentunit",
          thresholds=[(None, "green"), (0.2, "orange"), (0.3, "red")])
    b.add("stat", "Дрифт предсказаний (PSI)", [q("max(credit_scoring_prediction_drift_score)")], w=6, h=5,
          thresholds=[(None, "green"), (0.1, "orange"), (0.25, "red")])
    b.add("stat", "ROC-AUC на размеченных (30д)", [q('max(credit_scoring_model_roc_auc{window="labeled_30d"})')], w=6, h=5,
          thresholds=[(None, "red"), (0.74, "orange"), (0.77, "green")], description="Concept drift: качество на заявках, по которым уже известен исход")
    b.add("stat", "Последний прогон монитора", [q("time() - max(credit_scoring_drift_last_run_timestamp_seconds)")], w=6, h=5, unit="s",
          thresholds=[(None, "green"), (7200, "orange"), (10800, "red")])
    b.add("timeseries", "Drift score по признакам", [q("max by (feature) (credit_scoring_feature_drift_score)", "{{feature}}")], w=12, h=9)
    b.add("bargauge", "Текущий drift score (топ признаков)", [q("topk(10, max by (feature) (credit_scoring_feature_drift_score))", "{{feature}}", instant=True)],
          w=12, h=9, thresholds=[(None, "green"), (0.1, "orange"), (0.2, "red")],
          options={"orientation": "horizontal", "displayMode": "gradient"})
    b.add("timeseries", "Качество во времени (concept drift)", [
        q("max by (metric, window) (credit_scoring_model_roc_auc)", "ROC-AUC {{window}}"),
        q("max by (window) (credit_scoring_model_f1)", "F1 {{window}}"),
    ], w=12)
    b.add("heatmap", "Входной признак PAY_0 (статус платежа)", [q('sum by (le) (increase(model_input_feature_value_bucket{feature="PAY_0"}[10m]))', "{{le}}", format="heatmap")],
          w=12, options={"calculate": False})
    return b


def infrastructure() -> Board:
    b = Board("cs-infra", "Credit Scoring · Инфраструктура", ["credit-scoring", "infra"])
    b.row("Кластер")
    b.add("stat", "Ноды", [q("count(kube_node_info)")], w=6, h=5)
    b.add("stat", "Ноды GPU", [q('count(kube_node_labels{label_workload_type="gpu"}) or vector(0)')], w=6, h=5)
    b.add("stat", "Поды не Running", [q('sum(kube_pod_status_phase{namespace=~"credit-scoring-.*",phase!~"Running|Succeeded"})')], w=6, h=5,
          thresholds=[(None, "green"), (1, "red")])
    b.add("stat", "Срабатывающие алерты", [q('count(ALERTS{alertstate="firing",severity=~"critical|warning"}) or vector(0)')], w=6, h=5,
          thresholds=[(None, "green"), (1, "orange"), (3, "red")])
    b.add("timeseries", "CPU нод", [q('1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m]))', "{{instance}}")], w=8, unit="percentunit")
    b.add("timeseries", "Память нод", [q("1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes", "{{instance}}")], w=8, unit="percentunit")
    b.add("timeseries", "Диск нод (/)", [q('1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}', "{{instance}}")], w=8, unit="percentunit")
    b.row("Сеть и ingress")
    b.add("timeseries", "Ingress RPS по статусам", [q('sum by (status) (rate(nginx_ingress_controller_requests{ingress=~"credit-scoring.*"}[2m]))', "{{status}}")], w=12, unit="reqps")
    b.add("timeseries", "Сеть подов credit-scoring", [
        q('sum(rate(container_network_receive_bytes_total{namespace=~"credit-scoring-.*"}[2m]))', "rx"),
        q('sum(rate(container_network_transmit_bytes_total{namespace=~"credit-scoring-.*"}[2m]))', "tx"),
    ], w=12, unit="Bps")
    b.row("Batch-задачи")
    b.add("timeseries", "Переобучение: длительность и результат", [
        q("credit_scoring_retrain_duration_seconds", "длительность"),
        q("credit_scoring_retrain_last_success_timestamp_seconds", "последний успех"),
    ], w=12)
    b.add("table", "CronJob / Job статусы", [q('kube_job_status_failed{namespace=~"credit-scoring-.*"} > 0', "{{job_name}}", instant=True, format="table")], w=12)
    return b


def logs() -> Board:
    var = {"name": "level", "label": "Уровень", "type": "custom", "query": "ERROR,WARNING,INFO",
           "current": {"text": "ERROR", "value": "ERROR"}, "includeAll": True, "multi": True,
           "options": []}
    b = Board("cs-logs", "Credit Scoring · Логи (Loki)", ["credit-scoring", "logs"], variables=[var])
    b.add("timeseries", "Объём логов по уровням", [q('sum by (level) (count_over_time({app="credit-scoring-api"} | json [1m]))', "{{level}}")],
          w=12, ds=LOKI)
    b.add("timeseries", "Предсказания из логов по группам A/B", [
        q('sum by (variant) (count_over_time({app="credit-scoring-api", logger="predictions"} [1m]))', "{{variant}}")], w=12, ds=LOKI)
    b.add("logs", "Ошибки и предупреждения API", [q('{app="credit-scoring-api"} | json | level=~"$level" | level!="INFO"')], w=24, h=10, ds=LOKI,
          options={"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending", "prettifyLogMessage": True})
    b.add("logs", "Поток решений (последние)", [q('{app="credit-scoring-api", logger="predictions"} | json | line_format "{{.decision}} p={{.probability}} {{.model_version}} {{.variant}} {{.request_id}}"')],
          w=24, h=10, ds=LOKI, options={"showTime": True, "sortOrder": "Descending"})
    return b


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for board in (api_overview(), model_monitoring(), infrastructure(), logs()):
        path = OUT / f"{board.uid}.json"
        path.write_text(json.dumps(board.json(), ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        print(f"{path.name}: {len(board.panels)} панелей")


if __name__ == "__main__":
    main()
