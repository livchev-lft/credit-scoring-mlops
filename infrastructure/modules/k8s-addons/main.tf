# Платформенные компоненты кластера:
#   ingress-nginx      — вход HTTP(S) через Yandex NLB
#   cert-manager       — TLS-сертификаты Let's Encrypt
#   istio              — service mesh для blue-green / canary (traffic splitting)
#   argo-rollouts      — прогрессивная доставка с автоматическим rollback по метрикам Prometheus
#   seldon-core        — (опционально) управление моделями, A/B и shadow через SeldonDeployment
#   cluster-autoscaler встроен в Managed Kubernetes (scale_policy.auto_scale у node group)

resource "helm_release" "ingress_nginx" {
  name             = "ingress-nginx"
  repository       = "https://kubernetes.github.io/ingress-nginx"
  chart            = "ingress-nginx"
  version          = var.chart_versions.ingress_nginx
  namespace        = "ingress-nginx"
  create_namespace = true

  values = [yamlencode({
    controller = {
      replicaCount = var.environment == "production" ? 3 : 1
      service = {
        externalTrafficPolicy = "Local"
        loadBalancerIP        = var.ingress_static_ip
      }
      metrics = {
        enabled        = true
        serviceMonitor = { enabled = true, additionalLabels = { release = "kube-prometheus-stack" } }
      }
      config = {
        "use-forwarded-headers" = "true"
        "log-format-escape-json" = "true"
        "log-format-upstream" = "{\"ts\":\"$time_iso8601\",\"request_id\":\"$req_id\",\"status\":$status,\"method\":\"$request_method\",\"uri\":\"$uri\",\"duration\":$request_time,\"upstream\":\"$upstream_addr\"}"
      }
      podDisruptionBudget = { enabled = true, minAvailable = 1 }
    }
  })]
}

resource "helm_release" "cert_manager" {
  name             = "cert-manager"
  repository       = "https://charts.jetstack.io"
  chart            = "cert-manager"
  version          = var.chart_versions.cert_manager
  namespace        = "cert-manager"
  create_namespace = true
  values           = [yamlencode({ crds = { enabled = true } })]
}

resource "helm_release" "istio_base" {
  count            = var.enable_istio ? 1 : 0
  name             = "istio-base"
  repository       = "https://istio-release.storage.googleapis.com/charts"
  chart            = "base"
  version          = var.chart_versions.istio
  namespace        = "istio-system"
  create_namespace = true
}

resource "helm_release" "istiod" {
  count      = var.enable_istio ? 1 : 0
  name       = "istiod"
  repository = "https://istio-release.storage.googleapis.com/charts"
  chart      = "istiod"
  version    = var.chart_versions.istio
  namespace  = "istio-system"
  values = [yamlencode({
    meshConfig = { accessLogFile = "/dev/stdout", accessLogEncoding = "JSON" }
    pilot      = { autoscaleMin = var.environment == "production" ? 2 : 1 }
  })]
  depends_on = [helm_release.istio_base]
}

resource "helm_release" "istio_ingressgateway" {
  count            = var.enable_istio ? 1 : 0
  name             = "istio-ingressgateway"
  repository       = "https://istio-release.storage.googleapis.com/charts"
  chart            = "gateway"
  version          = var.chart_versions.istio
  namespace        = "istio-ingress"
  create_namespace = true
  depends_on       = [helm_release.istiod]
}

resource "helm_release" "argo_rollouts" {
  name             = "argo-rollouts"
  repository       = "https://argoproj.github.io/argo-helm"
  chart            = "argo-rollouts"
  version          = var.chart_versions.argo_rollouts
  namespace        = "argo-rollouts"
  create_namespace = true
  values = [yamlencode({
    controller = {
      metrics = { enabled = true, serviceMonitor = { enabled = true, additionalLabels = { release = "kube-prometheus-stack" } } }
    }
    dashboard = { enabled = var.environment != "production" }
  })]
}

resource "helm_release" "seldon_core" {
  count            = var.enable_seldon ? 1 : 0
  name             = "seldon-core"
  repository       = "https://storage.googleapis.com/seldon-charts"
  chart            = "seldon-core-operator"
  version          = var.chart_versions.seldon_core
  namespace        = "seldon-system"
  create_namespace = true
  values = [yamlencode({
    istio = { enabled = var.enable_istio, gateway = "istio-ingress/credit-scoring-gateway" }
  })]
  depends_on = [helm_release.istiod]
}

# GPU: NVIDIA device plugin (драйверы уже в образе ноды — gpu_environment = runc_drivers_cuda)
resource "helm_release" "nvidia_device_plugin" {
  count            = var.enable_gpu ? 1 : 0
  name             = "nvidia-device-plugin"
  repository       = "https://nvidia.github.io/k8s-device-plugin"
  chart            = "nvidia-device-plugin"
  version          = var.chart_versions.nvidia_device_plugin
  namespace        = "kube-system"
  values = [yamlencode({
    nodeSelector = { "workload-type" = "gpu" }
    tolerations  = [{ key = "nvidia.com/gpu", operator = "Exists", effect = "NoSchedule" }]
  })]
}
