# Однократная подготовка remote state: бакет для tfstate + сервисный аккаунт Terraform.
# Сам bootstrap хранит state локально (курица и яйцо); его state не содержит бизнес-ресурсов.
#
#   cd infrastructure/bootstrap
#   terraform init && terraform apply -var cloud_id=... -var folder_id=...
#   terraform output -raw tf_access_key   # -> GitHub Secret TF_STATE_ACCESS_KEY
#   terraform output -raw tf_secret_key   # -> GitHub Secret TF_STATE_SECRET_KEY

terraform {
  required_version = ">= 1.10"
  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "~> 0.130"
    }
  }
}

variable "cloud_id" {
  type = string
}

variable "folder_id" {
  type = string
}

variable "state_bucket" {
  type    = string
  default = "credit-scoring-tfstate"
}

provider "yandex" {
  cloud_id  = var.cloud_id
  folder_id = var.folder_id
}

resource "yandex_iam_service_account" "terraform" {
  name        = "terraform-ci"
  description = "Terraform в GitHub Actions"
}

# Права на создание инфраструктуры в каталоге — точечные admin-роли сервисов вместо широкой "editor"
resource "yandex_resourcemanager_folder_iam_member" "terraform" {
  for_each = toset([
    "k8s.admin", "vpc.admin", "kms.admin", "iam.serviceAccounts.admin", "container-registry.admin",
    "storage.admin", "resource-manager.admin", "logging.admin", "managed-redis.admin", "load-balancer.admin",
  ])
  folder_id = var.folder_id
  role      = each.value
  member    = "serviceAccount:${yandex_iam_service_account.terraform.id}"
}

resource "yandex_iam_service_account_static_access_key" "terraform" {
  service_account_id = yandex_iam_service_account.terraform.id
  description        = "Доступ к бакету tfstate"
}

resource "yandex_kms_symmetric_key" "tfstate" {
  name              = "tfstate-sse"
  default_algorithm = "AES_256"
  rotation_period   = "8760h"
}

resource "yandex_storage_bucket" "tfstate" {
  bucket     = var.state_bucket
  access_key = yandex_iam_service_account_static_access_key.terraform.access_key
  secret_key = yandex_iam_service_account_static_access_key.terraform.secret_key

  versioning {
    enabled = true # история state — откат при повреждении
  }

  anonymous_access_flags {
    read = false
    list = false
  }

  server_side_encryption_configuration {
    rule {
      apply_server_side_encryption_by_default {
        kms_master_key_id = yandex_kms_symmetric_key.tfstate.id
        sse_algorithm     = "aws:kms"
      }
    }
  }

  depends_on = [yandex_resourcemanager_folder_iam_member.terraform]
}

output "tf_access_key" {
  value     = yandex_iam_service_account_static_access_key.terraform.access_key
  sensitive = true
}

output "tf_secret_key" {
  value     = yandex_iam_service_account_static_access_key.terraform.secret_key
  sensitive = true
}

output "state_bucket" {
  value = yandex_storage_bucket.tfstate.bucket
}
