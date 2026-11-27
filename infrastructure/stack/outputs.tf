output "cluster_id" {
  value = module.kubernetes.cluster_id
}

output "cluster_endpoint" {
  value = module.kubernetes.external_endpoint
}

output "cluster_ca_certificate" {
  value     = module.kubernetes.cluster_ca_certificate
  sensitive = true
}

output "kubeconfig_command" {
  value = module.kubernetes.kubeconfig_command
}

output "registry_url" {
  value = module.storage.registry_url
}

output "buckets" {
  value = module.storage.bucket_names
}

output "redis_host" {
  value = module.storage.redis_host
}

output "storage_access_key" {
  value     = module.storage.storage_access_key
  sensitive = true
}

output "storage_secret_key" {
  value     = module.storage.storage_secret_key
  sensitive = true
}
