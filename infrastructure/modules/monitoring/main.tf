# Observability-стек в кластере (Helm):
#   kube-prometheus-stack — Prometheus, Alertmanager, Grafana, node-exporter, kube-state-metrics
#   loki + promtail       — централизованные логи
#   prometheus-pushgateway — метрики batch-задач (дрифт-монитор, переобучение)
# Дашборды и правила алертов берутся из каталога monitoring/ репозитория (единый источник).

resource "kubernetes_namespace" "monitoring" {
  metadata {
    name = "monitoring"
    labels = {
      "app.kubernetes.io/part-of" = "credit-scoring"
    }
  }
}

resource "kubernetes_secret" "grafana_admin" {
  metadata {
    name      = "grafana-admin"
    namespace = kubernetes_namespace.monitoring.metadata[0].name
  }
  data = {
    admin-user     = "admin"
    admin-password = var.grafana_admin_password
  }
}

resource "kubernetes_secret" "alertmanager_telegram" {
  metadata {
    name      = "alertmanager-telegram"
    namespace = kubernetes_namespace.monitoring.metadata[0].name
  }
  data = {
    bot-token = var.telegram_bot_token
  }
}

# Дашборды Grafana: ConfigMap с лейблом grafana_dashboard подхватывается sidecar'ом
resource "kubernetes_config_map" "dashboards" {
  for_each = fileset("${var.repo_root}/monitoring/grafana/dashboards", "*.json")

  metadata {
    name      = "dashboard-${trimsuffix(each.value, ".json")}"
    namespace = kubernetes_namespace.monitoring.metadata[0].name
    labels    = { grafana_dashboard = "1" }
  }
  data = {
    (each.value) = file("${var.repo_root}/monitoring/grafana/dashboards/${each.value}")
  }
}

resource "helm_release" "kube_prometheus_stack" {
  name       = "kube-prometheus-stack"
  repository = "https://prometheus-community.github.io/helm-charts"
  chart      = "kube-prometheus-stack"
  version    = var.chart_versions.kube_prometheus_stack
  namespace  = kubernetes_namespace.monitoring.metadata[0].name
  timeout    = 900

  values = [
    file("${var.repo_root}/monitoring/helm/kube-prometheus-stack-values.yaml"),
    yamlencode({
      prometheus = {
        prometheusSpec = {
          retention = var.prometheus_retention
          storageSpec = {
            volumeClaimTemplate = {
              spec = {
                storageClassName = "yc-network-ssd"
                accessModes      = ["ReadWriteOnce"]
                resources        = { requests = { storage = var.prometheus_storage } }
              }
            }
          }
        }
      }
      grafana = {
        admin = { existingSecret = kubernetes_secret.grafana_admin.metadata[0].name }
      }
    }),
  ]
}

resource "helm_release" "loki" {
  name       = "loki"
  repository = "https://grafana.github.io/helm-charts"
  chart      = "loki"
  version    = var.chart_versions.loki
  namespace  = kubernetes_namespace.monitoring.metadata[0].name
  timeout    = 600

  values = [
    file("${var.repo_root}/monitoring/helm/loki-values.yaml"),
    yamlencode({
      loki = {
        storage = {
          type = "s3"
          bucketNames = { chunks = var.loki_bucket, ruler = var.loki_bucket, admin = var.loki_bucket }
          s3 = {
            endpoint         = "https://storage.yandexcloud.net"
            region           = "ru-central1"
            accessKeyId      = var.s3_access_key
            secretAccessKey  = var.s3_secret_key
            s3ForcePathStyle = true
          }
        }
      }
    }),
  ]
}

resource "helm_release" "promtail" {
  name       = "promtail"
  repository = "https://grafana.github.io/helm-charts"
  chart      = "promtail"
  version    = var.chart_versions.promtail
  namespace  = kubernetes_namespace.monitoring.metadata[0].name
  values     = [file("${var.repo_root}/monitoring/helm/promtail-values.yaml")]
  depends_on = [helm_release.loki]
}

resource "helm_release" "pushgateway" {
  name       = "prometheus-pushgateway"
  repository = "https://prometheus-community.github.io/helm-charts"
  chart      = "prometheus-pushgateway"
  version    = var.chart_versions.pushgateway
  namespace  = kubernetes_namespace.monitoring.metadata[0].name
  values = [yamlencode({
    serviceMonitor = { enabled = true, namespace = "monitoring", additionalLabels = { release = "kube-prometheus-stack" } }
  })]
  depends_on = [helm_release.kube_prometheus_stack]
}
