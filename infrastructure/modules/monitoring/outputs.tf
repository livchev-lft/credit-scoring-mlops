output "namespace" {
  value = kubernetes_namespace.monitoring.metadata[0].name
}

output "pushgateway_url" {
  value = "http://prometheus-pushgateway.monitoring.svc:9091"
}

output "loki_url" {
  value = "http://loki-gateway.monitoring.svc"
}
