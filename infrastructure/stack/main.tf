# Композиция модулей платформы. Окружения (environments/*) отличаются только переменными.

locals {
  name = "cs-${var.environment}"
  labels = {
    project     = "credit-scoring"
    environment = var.environment
    managed-by  = "terraform"
  }
}

module "network" {
  source = "../modules/network"

  name                  = local.name
  environment           = var.environment
  subnets               = var.subnets
  master_allowed_cidrs  = var.master_allowed_cidrs
  ingress_allowed_cidrs = var.ingress_allowed_cidrs
  labels                = local.labels
}

module "kubernetes" {
  source = "../modules/kubernetes"

  name            = local.name
  environment     = var.environment
  folder_id       = var.folder_id
  network_id      = module.network.network_id
  subnet_ids      = module.network.subnet_ids
  sg_main_id      = module.network.sg_k8s_main_id
  sg_master_id    = module.network.sg_k8s_master_id
  sg_public_id    = module.network.sg_k8s_public_id
  k8s_version     = var.k8s_version
  regional_master = var.regional_master
  cpu_node        = var.cpu_node
  gpu_node        = var.gpu_node
  labels          = local.labels
}

module "storage" {
  source = "../modules/storage"

  name           = local.name
  environment    = var.environment
  folder_id      = var.folder_id
  bucket_suffix  = substr(var.folder_id, 0, 8)
  network_id     = module.network.network_id
  subnet_ids     = module.network.subnet_ids
  sg_redis_id    = module.network.sg_redis_id
  redis          = var.redis
  redis_password = var.redis_password
  labels         = local.labels
}

module "k8s_addons" {
  source = "../modules/k8s-addons"

  environment   = var.environment
  enable_istio  = var.enable_istio
  enable_seldon = var.enable_seldon
  enable_gpu    = var.gpu_node.enabled

  depends_on = [module.kubernetes]
}

module "monitoring" {
  source = "../modules/monitoring"

  repo_root              = var.repo_root
  grafana_admin_password = var.grafana_admin_password
  telegram_bot_token     = var.telegram_bot_token
  prometheus_retention   = var.environment == "production" ? "30d" : "7d"
  prometheus_storage     = var.environment == "production" ? "100Gi" : "20Gi"
  loki_bucket            = module.storage.bucket_names["loki"]
  s3_access_key          = module.storage.storage_access_key
  s3_secret_key          = module.storage.storage_secret_key

  depends_on = [module.kubernetes]
}
