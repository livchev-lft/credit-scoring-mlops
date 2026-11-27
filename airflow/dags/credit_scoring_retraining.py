"""Airflow DAGs кредитного скоринга.

credit_scoring_drift_check   (ежечасно)  дрифт-монитор -> при дрифте триггерит переобучение
credit_scoring_new_data      (сенсор)    появились новые размеченные данные в S3 -> переобучение
credit_scoring_retraining    (еженедельно + по триггерам)
    check_data_drift -> retrain_model -> validate_new_model -> [deploy_canary_release | notify_rejected]

Тяжёлые шаги идут в KubernetesPodOperator (изоляция зависимостей, GPU-нода для обучения),
лёгкие — PythonOperator. Переменные Airflow: image_registry, mlflow_tracking_uri, dvc_remote_url,
models_bucket, drift_bucket, use_gpu. Connection: aws_yandex (S3 Object Storage).
"""

import json
from datetime import datetime, timedelta

from kubernetes.client import models as k8s

from airflow import DAG
from airflow.models import Variable
from airflow.operators.empty import EmptyOperator
from airflow.operators.python import BranchPythonOperator, PythonOperator, ShortCircuitOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.providers.amazon.aws.sensors.s3 import S3KeySensor
from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
from airflow.providers.cncf.kubernetes.secret import Secret

NAMESPACE = "ml-training"
REGISTRY = Variable.get("image_registry", default_var="cr.yandex/REGISTRY_ID")
TRAINER_IMAGE = f"{REGISTRY}/credit-scoring-trainer:latest"
USE_GPU = Variable.get("use_gpu", default_var="false").lower() == "true"

default_args = {
    "owner": "ml-team",
    "depends_on_past": False,
    "start_date": datetime(2026, 1, 1),
    "retries": 2,
    "retry_delay": timedelta(minutes=5),
    "retry_exponential_backoff": True,
    "email_on_failure": False,
}

# Секреты из K8s Secret ml-jobs-secrets (создаётся CI), а не из переменных Airflow
S3_SECRETS = [
    Secret("env", "AWS_ACCESS_KEY_ID", "ml-jobs-secrets", "AWS_ACCESS_KEY_ID"),
    Secret("env", "AWS_SECRET_ACCESS_KEY", "ml-jobs-secrets", "AWS_SECRET_ACCESS_KEY"),
]
COMMON_ENV = {
    "MLFLOW_TRACKING_URI": "{{ var.value.get('mlflow_tracking_uri', '') }}",
    "AWS_ENDPOINT_URL": "https://storage.yandexcloud.net",
    "PUSHGATEWAY_URL": "http://prometheus-pushgateway.monitoring.svc:9091",
    "LOKI_URL": "http://loki-gateway.monitoring.svc",
    "DVC_REMOTE_URL": "{{ var.value.get('dvc_remote_url', '') }}",
}


def pod(task_id: str, arguments: list[str], gpu: bool = False, **kw) -> KubernetesPodOperator:
    resources = k8s.V1ResourceRequirements(
        requests={"cpu": "2", "memory": "4Gi"},
        limits={"cpu": "4", "memory": "8Gi", **({"nvidia.com/gpu": "1"} if gpu else {})},
    )
    return KubernetesPodOperator(
        task_id=task_id,
        name=task_id.replace("_", "-"),
        namespace=NAMESPACE,
        image=TRAINER_IMAGE.replace(":latest", ":gpu") if gpu else TRAINER_IMAGE,
        arguments=arguments,
        env_vars=COMMON_ENV,
        secrets=S3_SECRETS,
        container_resources=resources,
        node_selector={"workload-type": "gpu" if gpu else "cpu"},
        tolerations=[k8s.V1Toleration(key="nvidia.com/gpu", operator="Exists", effect="NoSchedule")] if gpu else None,
        on_finish_action="delete_pod",
        get_logs=True,
        do_xcom_push=True,
        startup_timeout_seconds=900,  # GPU-нода может подниматься с нуля (autoscaler)
        **kw,
    )


# =====================================================================================
# 1. Ежечасная проверка дрифта -> триггер переобучения
# =====================================================================================
with DAG(
    "credit_scoring_drift_check",
    default_args=default_args,
    description="Мониторинг data/prediction/concept drift (Evidently) и триггер переобучения",
    schedule="15 * * * *",
    catchup=False,
    max_active_runs=1,
    tags=["mlops", "monitoring", "drift"],
) as drift_dag:
    run_monitor = pod("run_drift_monitor", [
        "scripts/monitoring/drift_monitor.py", "--source=loki", "--window-hours=24",
        "--reference=s3://{{ var.value.models_bucket }}/reference/train.csv",
        "--labeled=s3://{{ var.value.models_bucket }}/labeled/last_30d.csv",
        "--pushgateway=http://prometheus-pushgateway.monitoring.svc:9091",
        "--report-bucket={{ var.value.drift_bucket }}",
        "--output=/airflow/xcom/return.json",
    ])

    def _drift_detected(ti) -> bool:
        res = ti.xcom_pull(task_ids="run_drift_monitor") or {}
        print(json.dumps(res, ensure_ascii=False))
        return bool(res.get("drift_detected"))

    drift_gate = ShortCircuitOperator(task_id="drift_gate", python_callable=_drift_detected)
    trigger_retrain = TriggerDagRunOperator(
        task_id="trigger_retraining",
        trigger_dag_id="credit_scoring_retraining",
        conf={"trigger": "drift", "reasons": "{{ ti.xcom_pull(task_ids='run_drift_monitor')['reasons'] }}"},
        reset_dag_run=False,
        wait_for_completion=False,
    )
    run_monitor >> drift_gate >> trigger_retrain


# =====================================================================================
# 2. Триггер по данным: новая выгрузка размеченных заявок из DWH
# =====================================================================================
with DAG(
    "credit_scoring_new_data",
    default_args=default_args,
    description="Сенсор новых размеченных данных в Object Storage -> переобучение",
    schedule="0 6 * * *",
    catchup=False,
    tags=["mlops", "data-trigger"],
) as data_dag:
    wait_for_data = S3KeySensor(
        task_id="wait_for_labeled_batch",
        bucket_name="{{ var.value.models_bucket }}",
        bucket_key="labeled/incoming/{{ ds }}.csv",
        aws_conn_id="aws_yandex",
        mode="reschedule",           # не держит слот воркера во время ожидания
        poke_interval=600,
        timeout=6 * 3600,
        soft_fail=True,              # нет выгрузки сегодня — не ошибка
    )
    trigger = TriggerDagRunOperator(
        task_id="trigger_retraining",
        trigger_dag_id="credit_scoring_retraining",
        conf={"trigger": "new_data", "new_data": "s3://{{ var.value.models_bucket }}/labeled/incoming/{{ ds }}.csv"},
    )
    wait_for_data >> trigger


# =====================================================================================
# 3. Переобучение
# =====================================================================================
with DAG(
    "credit_scoring_retraining",
    default_args=default_args,
    description="Automated retraining pipeline for credit scoring model",
    schedule=timedelta(weeks=1),
    catchup=False,
    max_active_runs=1,
    tags=["mlops", "retraining"],
    params={"trigger": "schedule", "new_data": "", "reasons": ""},
) as dag:

    def check_drift_task(**context) -> dict:
        """Собирает причину запуска: расписание / дрифт / новые данные (для логов, MLflow и PR)."""
        conf = context["dag_run"].conf or {}
        info = {"trigger": conf.get("trigger", "schedule"), "new_data": conf.get("new_data", ""),
                "reasons": conf.get("reasons", "")}
        print("retraining trigger:", info)
        return info

    check_drift = PythonOperator(task_id="check_data_drift", python_callable=check_drift_task)

    retrain_model = pod(
        "retrain_model",
        ["-m", "credit_scoring.retrain", "train",
         "--trigger={{ ti.xcom_pull(task_ids='check_data_drift')['trigger'] }}",
         "--version=v2.{{ ts_nodash | lower }}-nn",
         "--new-data={{ ti.xcom_pull(task_ids='check_data_drift')['new_data'] }}"],  # пусто = без новых данных
        gpu=USE_GPU,
        execution_timeout=timedelta(hours=2),
    )

    def validate_model_task(ti) -> str:
        res = ti.xcom_pull(task_ids="retrain_model") or {}
        print(json.dumps(res, indent=2, ensure_ascii=False))
        ti.xcom_push(key="model_version", value=res.get("model_version"))
        ti.xcom_push(key="summary", value=json.dumps(res, ensure_ascii=False))
        return "deploy_canary_release" if res.get("approved") else "notify_rejected"

    validate_model = BranchPythonOperator(task_id="validate_new_model", python_callable=validate_model_task)

    # Публикация = PR с новым dvc.lock; дальше CI: тесты -> staging (shadow) -> production canary
    deploy_canary = pod(
        "deploy_canary_release",
        ["-m", "credit_scoring.retrain", "publish",
         "--version={{ ti.xcom_pull(task_ids='validate_new_model', key='model_version') }}",
         "--summary={{ ti.xcom_pull(task_ids='validate_new_model', key='summary') }}"],
        secrets=S3_SECRETS + [
            Secret("env", "GITHUB_TOKEN", "retrain-bot-github", "token"),
            Secret("env", "GITHUB_REPOSITORY", "retrain-bot-github", "repository"),
        ],
        do_xcom_push=False,
    )

    notify_rejected = PythonOperator(
        task_id="notify_rejected",
        python_callable=lambda ti: print("Модель не прошла quality gates:",
                                         ti.xcom_pull(task_ids="validate_new_model", key="summary")),
    )
    done = EmptyOperator(task_id="done", trigger_rule="none_failed_min_one_success")

    check_drift >> retrain_model >> validate_model >> [deploy_canary, notify_rejected] >> done
