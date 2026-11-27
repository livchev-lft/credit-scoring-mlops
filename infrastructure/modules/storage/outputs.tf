output "bucket_names" {
  value = { for k, b in yandex_storage_bucket.this : k => b.bucket }
}

output "registry_id" {
  value = yandex_container_registry.this.id
}

output "registry_url" {
  value = "cr.yandex/${yandex_container_registry.this.id}"
}

output "storage_access_key" {
  value     = yandex_iam_service_account_static_access_key.storage.access_key
  sensitive = true
}

output "storage_secret_key" {
  value     = yandex_iam_service_account_static_access_key.storage.secret_key
  sensitive = true
}

output "ci_service_account_id" {
  value = yandex_iam_service_account.ci.id
}

output "redis_host" {
  value = try(yandex_mdb_redis_cluster.cache[0].host[0].fqdn, null)
}
