terraform {
  required_version = ">= 1.10" # use_lockfile в S3-бэкенде

  # Remote state в Yandex Object Storage (бакет создаётся в infrastructure/bootstrap).
  # Ключи доступа: AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY из GitHub Secrets.
  backend "s3" {
    endpoints = {
      s3 = "https://storage.yandexcloud.net"
    }
    bucket = "credit-scoring-tfstate"
    key    = "staging/terraform.tfstate"
    region = "ru-central1"

    use_lockfile                = true # блокировка state через lock-объект в бакете
    skip_region_validation      = true
    skip_credentials_validation = true
    skip_requesting_account_id  = true
    skip_s3_checksum            = true
  }

  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "~> 0.130"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "~> 2.15"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 2.33"
    }
  }
}

provider "yandex" {
  cloud_id  = var.cloud_id
  folder_id = var.folder_id
  zone      = "ru-central1-a"
  # Аутентификация: YC_SERVICE_ACCOUNT_KEY_FILE или YC_TOKEN из окружения CI
}

# Провайдеры Kubernetes/Helm получают токен через yc CLI (короткоживущий IAM-токен)
provider "kubernetes" {
  host                   = module.stack.cluster_endpoint
  cluster_ca_certificate = module.stack.cluster_ca_certificate
  exec {
    api_version = "client.authentication.k8s.io/v1beta1"
    command     = "yc"
    args        = ["managed-kubernetes", "create-token"]
  }
}

provider "helm" {
  kubernetes {
    host                   = module.stack.cluster_endpoint
    cluster_ca_certificate = module.stack.cluster_ca_certificate
    exec {
      api_version = "client.authentication.k8s.io/v1beta1"
      command     = "yc"
      args        = ["managed-kubernetes", "create-token"]
    }
  }
}

module "stack" {
  source = "../../stack"

  environment          = "staging"
  folder_id            = var.folder_id
  repo_root            = abspath("${path.root}/../../..")
  subnets              = var.subnets
  master_allowed_cidrs = var.master_allowed_cidrs
  regional_master      = false

  cpu_node = {
    platform_id = "standard-v3"
    cores       = 2
    memory      = 8
    disk_size   = 64
    min         = 2
    max         = 4
  }

  gpu_node = {
    enabled     = false # на staging GPU не нужен: обучение идёт на CPU-нодах
    platform_id = "standard-v3-t4"
    cores       = 4
    memory      = 16
    gpus        = 1
    zone        = "ru-central1-a"
    max         = 1
    preemptible = true
  }

  redis = {
    enabled   = true
    preset    = "b3-c1-m4"
    disk_size = 16
    zones     = ["ru-central1-a"]
  }

  redis_password         = var.redis_password
  grafana_admin_password = var.grafana_admin_password
  telegram_bot_token     = var.telegram_bot_token
  enable_istio           = true
  enable_seldon          = true
}

output "cluster_id" {
  value = module.stack.cluster_id
}

output "kubeconfig_command" {
  value = module.stack.kubeconfig_command
}

output "registry_url" {
  value = module.stack.registry_url
}

output "buckets" {
  value = module.stack.buckets
}

output "redis_host" {
  value = module.stack.redis_host
}
