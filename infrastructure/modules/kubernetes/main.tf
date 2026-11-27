# Managed Kubernetes: региональный (production) или зональный (staging) мастер,
# шифрование секретов KMS, Calico network policy, группы нод CPU / GPU с автоскейлингом.

locals {
  zones       = keys(var.subnet_ids)
  master_zone = local.zones[0]
}

# --- Сервисные аккаунты и права (минимально необходимые роли) --------------------

resource "yandex_iam_service_account" "cluster" {
  name        = "${var.name}-k8s-cluster"
  description = "Управление ресурсами кластера (балансировщики, сеть)"
}

resource "yandex_iam_service_account" "nodes" {
  name        = "${var.name}-k8s-nodes"
  description = "Ноды: pull образов из Container Registry"
}

resource "yandex_resourcemanager_folder_iam_member" "cluster_roles" {
  for_each = toset([
    "k8s.clusters.agent",
    "vpc.publicAdmin",
    "load-balancer.admin",
    "logging.writer",
  ])
  folder_id = var.folder_id
  role      = each.value
  member    = "serviceAccount:${yandex_iam_service_account.cluster.id}"
}

resource "yandex_resourcemanager_folder_iam_member" "nodes_puller" {
  folder_id = var.folder_id
  role      = "container-registry.images.puller"
  member    = "serviceAccount:${yandex_iam_service_account.nodes.id}"
}

# --- KMS-ключ для шифрования Kubernetes Secrets в etcd ----------------------------

resource "yandex_kms_symmetric_key" "kms_key" {
  name              = "${var.name}-k8s-secrets"
  description       = "Envelope encryption секретов Kubernetes"
  default_algorithm = "AES_256"
  rotation_period   = "8760h"
}

resource "yandex_kms_symmetric_key_iam_binding" "cluster_kms" {
  symmetric_key_id = yandex_kms_symmetric_key.kms_key.id
  role             = "kms.keys.encrypterDecrypter"
  members          = ["serviceAccount:${yandex_iam_service_account.cluster.id}"]
}

# --- Лог-группа для логов мастера (audit, events, autoscaler) ---------------------

resource "yandex_logging_group" "k8s" {
  name             = "${var.name}-k8s-master"
  retention_period = var.environment == "production" ? "720h" : "72h"
}

# --- Кластер ------------------------------------------------------------------------

resource "yandex_kubernetes_cluster" "credit_scoring" {
  name        = "credit-scoring-${var.environment}"
  description = "Credit scoring platform (${var.environment})"
  network_id  = var.network_id

  cluster_ipv4_range       = var.cluster_ipv4_range
  service_ipv4_range       = var.service_ipv4_range
  network_policy_provider  = "CALICO"
  release_channel          = var.release_channel
  service_account_id       = yandex_iam_service_account.cluster.id
  node_service_account_id  = yandex_iam_service_account.nodes.id

  master {
    version            = var.k8s_version
    public_ip          = var.master_public_ip
    security_group_ids = [var.sg_main_id, var.sg_master_id]

    dynamic "zonal" {
      for_each = var.regional_master ? [] : [1]
      content {
        zone      = local.master_zone
        subnet_id = var.subnet_ids[local.master_zone]
      }
    }

    dynamic "regional" {
      for_each = var.regional_master ? [1] : []
      content {
        region = "ru-central1"
        dynamic "location" {
          for_each = var.subnet_ids
          content {
            zone      = location.key
            subnet_id = location.value
          }
        }
      }
    }

    maintenance_policy {
      auto_upgrade = true
      maintenance_window {
        day        = "sunday"
        start_time = "02:00"
        duration   = "3h"
      }
    }

    master_logging {
      enabled                    = true
      log_group_id               = yandex_logging_group.k8s.id
      kube_apiserver_enabled     = true
      cluster_autoscaler_enabled = true
      events_enabled             = true
      audit_enabled              = true
    }
  }

  kms_provider {
    key_id = yandex_kms_symmetric_key.kms_key.id
  }

  labels = var.labels

  depends_on = [
    yandex_resourcemanager_folder_iam_member.cluster_roles,
    yandex_resourcemanager_folder_iam_member.nodes_puller,
    yandex_kms_symmetric_key_iam_binding.cluster_kms,
  ]
}

# --- CPU node group: API, frontend, мониторинг, Airflow ----------------------------

resource "yandex_kubernetes_node_group" "cpu_nodes" {
  cluster_id  = yandex_kubernetes_cluster.credit_scoring.id
  name        = "cpu-nodes-${var.environment}"
  description = "Основной пул: сервинг модели и платформенные сервисы"
  version     = var.k8s_version

  instance_template {
    platform_id = var.cpu_node.platform_id

    resources {
      cores         = var.cpu_node.cores
      memory        = var.cpu_node.memory
      core_fraction = 100
    }

    boot_disk {
      type = "network-ssd"
      size = var.cpu_node.disk_size
    }

    network_interface {
      nat                = false # ноды без публичных IP, исходящий трафик через NAT-шлюз
      subnet_ids         = values(var.subnet_ids)
      security_group_ids = [var.sg_main_id, var.sg_public_id]
    }

    # Прерываемые ВМ на staging дешевле в ~3 раза; в production — только обычные
    scheduling_policy {
      preemptible = var.environment != "production"
    }

    container_runtime {
      type = "containerd"
    }
  }

  scale_policy {
    auto_scale {
      min     = var.cpu_node.min
      max     = var.cpu_node.max
      initial = var.cpu_node.min
    }
  }

  allocation_policy {
    dynamic "location" {
      for_each = local.zones
      content {
        zone = location.value
      }
    }
  }

  deploy_policy {
    max_expansion   = 2
    max_unavailable = 1
  }

  maintenance_policy {
    auto_upgrade = true
    auto_repair  = true
    maintenance_window {
      day        = "sunday"
      start_time = "03:00"
      duration   = "3h"
    }
  }

  node_labels = {
    "workload-type" = "cpu"
    "environment"   = var.environment
  }
}

# --- GPU node group: переобучение и батч-скоринг (scale-to-zero) --------------------

resource "yandex_kubernetes_node_group" "gpu_nodes" {
  count = var.gpu_node.enabled ? 1 : 0

  cluster_id  = yandex_kubernetes_cluster.credit_scoring.id
  name        = "gpu-nodes-${var.environment}"
  description = "GPU-пул для обучения/батч-инференса; масштабируется с нуля"
  version     = var.k8s_version

  instance_template {
    platform_id = var.gpu_node.platform_id

    resources {
      cores  = var.gpu_node.cores
      memory = var.gpu_node.memory
      gpus   = var.gpu_node.gpus
    }

    boot_disk {
      type = "network-ssd"
      size = 96
    }

    network_interface {
      nat                = false
      subnet_ids         = [var.subnet_ids[var.gpu_node.zone]]
      security_group_ids = [var.sg_main_id]
    }

    scheduling_policy {
      preemptible = var.gpu_node.preemptible
    }

    gpu_settings {
      gpu_environment = "runc_drivers_cuda" # драйверы NVIDIA предустановлены
    }

    container_runtime {
      type = "containerd"
    }
  }

  scale_policy {
    auto_scale {
      min     = 0
      max     = var.gpu_node.max
      initial = 0
    }
  }

  allocation_policy {
    location {
      zone = var.gpu_node.zone # GPU-платформы доступны не во всех зонах
    }
  }

  node_labels = {
    "workload-type"          = "gpu"
    "nvidia.com/gpu.present" = "true"
  }

  # Только поды с явным toleration (тренировка) попадают на дорогие GPU-ноды
  node_taints = ["nvidia.com/gpu=true:NoSchedule"]
}
