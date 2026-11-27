# Хранилища: Object Storage (DVC-данные, артефакты MLflow, модели, отчёты дрифта),
# Container Registry для образов и Managed Redis для кеша предсказаний.

resource "yandex_iam_service_account" "storage" {
  name        = "${var.name}-storage"
  description = "Доступ приложений (DVC, MLflow, Airflow) к Object Storage"
}

resource "yandex_resourcemanager_folder_iam_member" "storage_editor" {
  folder_id = var.folder_id
  role      = "storage.editor"
  member    = "serviceAccount:${yandex_iam_service_account.storage.id}"
}

resource "yandex_iam_service_account_static_access_key" "storage" {
  service_account_id = yandex_iam_service_account.storage.id
  description        = "S3-ключ для DVC / MLflow / Airflow (кладётся в K8s Secret и GitHub Secrets)"
}

resource "yandex_kms_symmetric_key" "storage" {
  name              = "${var.name}-storage-sse"
  default_algorithm = "AES_256"
  rotation_period   = "8760h"
}

resource "yandex_kms_symmetric_key_iam_binding" "storage" {
  symmetric_key_id = yandex_kms_symmetric_key.storage.id
  role             = "kms.keys.encrypterDecrypter"
  members          = ["serviceAccount:${yandex_iam_service_account.storage.id}"]
}

locals {
  buckets = {
    dvc           = { versioning = true, expire_noncurrent_days = 180, expire_days = 0 }
    mlflow        = { versioning = true, expire_noncurrent_days = 365, expire_days = 0 }
    models        = { versioning = true, expire_noncurrent_days = 365, expire_days = 0 }
    drift-reports = { versioning = false, expire_noncurrent_days = 0, expire_days = 90 }
    loki          = { versioning = false, expire_noncurrent_days = 0, expire_days = 30 }
  }
}

resource "yandex_storage_bucket" "this" {
  for_each = local.buckets

  bucket     = "${var.name}-${each.key}-${var.bucket_suffix}"
  access_key = yandex_iam_service_account_static_access_key.storage.access_key
  secret_key = yandex_iam_service_account_static_access_key.storage.secret_key
  folder_id  = var.folder_id

  anonymous_access_flags {
    read        = false
    list        = false
    config_read = false
  }

  versioning {
    enabled = each.value.versioning
  }

  server_side_encryption_configuration {
    rule {
      apply_server_side_encryption_by_default {
        kms_master_key_id = yandex_kms_symmetric_key.storage.id
        sse_algorithm     = "aws:kms"
      }
    }
  }

  dynamic "lifecycle_rule" {
    for_each = each.value.expire_noncurrent_days > 0 ? [1] : []
    content {
      id      = "expire-noncurrent"
      enabled = true
      noncurrent_version_expiration {
        days = each.value.expire_noncurrent_days
      }
    }
  }

  dynamic "lifecycle_rule" {
    for_each = each.value.expire_days > 0 ? [1] : []
    content {
      id      = "expire-old-objects"
      enabled = true
      expiration {
        days = each.value.expire_days
      }
    }
  }

  tags = var.labels

  depends_on = [
    yandex_resourcemanager_folder_iam_member.storage_editor,
    yandex_kms_symmetric_key_iam_binding.storage,
  ]
}

# --- Container Registry ---------------------------------------------------------------

resource "yandex_container_registry" "this" {
  name      = "${var.name}-registry"
  folder_id = var.folder_id
  labels    = var.labels
}

# Ограничение push/pull по IP (сканирование уязвимостей образов — Trivy в CI)
resource "yandex_container_registry_ip_permission" "this" {
  count       = length(var.registry_push_cidrs) > 0 ? 1 : 0
  registry_id = yandex_container_registry.this.id
  push        = var.registry_push_cidrs
  pull        = var.registry_pull_cidrs
}

resource "yandex_iam_service_account" "ci" {
  name        = "${var.name}-ci"
  description = "GitHub Actions: push образов в Container Registry"
}

resource "yandex_container_registry_iam_binding" "ci_pusher" {
  registry_id = yandex_container_registry.this.id
  role        = "container-registry.images.pusher"
  members     = ["serviceAccount:${yandex_iam_service_account.ci.id}"]
}

# --- Managed Redis (кеш предсказаний) --------------------------------------------------

resource "yandex_mdb_redis_cluster" "cache" {
  count = var.redis.enabled ? 1 : 0

  name               = "${var.name}-redis"
  environment        = var.environment == "production" ? "PRODUCTION" : "PRESTABLE"
  network_id         = var.network_id
  security_group_ids = [var.sg_redis_id]
  tls_enabled        = true

  config {
    password         = var.redis_password
    version          = "7.2"
    maxmemory_policy = "ALLKEYS_LRU" # кеш: вытесняем самые старые ключи
  }

  resources {
    resource_preset_id = var.redis.preset
    disk_size          = var.redis.disk_size
    disk_type_id       = "network-ssd"
  }

  dynamic "host" {
    for_each = var.redis.zones
    content {
      zone      = host.value
      subnet_id = var.subnet_ids[host.value]
    }
  }

  maintenance_window {
    type = "WEEKLY"
    day  = "SUN"
    hour = 4
  }

  labels = var.labels
}
