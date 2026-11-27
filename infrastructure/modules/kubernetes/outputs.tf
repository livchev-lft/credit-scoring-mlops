output "cluster_id" {
  value = yandex_kubernetes_cluster.credit_scoring.id
}

output "cluster_name" {
  value = yandex_kubernetes_cluster.credit_scoring.name
}

output "external_endpoint" {
  value = yandex_kubernetes_cluster.credit_scoring.master[0].external_v4_endpoint
}

output "internal_endpoint" {
  value = yandex_kubernetes_cluster.credit_scoring.master[0].internal_v4_endpoint
}

output "cluster_ca_certificate" {
  value     = yandex_kubernetes_cluster.credit_scoring.master[0].cluster_ca_certificate
  sensitive = true
}

output "node_service_account_id" {
  value = yandex_iam_service_account.nodes.id
}

output "kubeconfig_command" {
  value = "yc managed-kubernetes cluster get-credentials ${yandex_kubernetes_cluster.credit_scoring.name} --external --force"
}
