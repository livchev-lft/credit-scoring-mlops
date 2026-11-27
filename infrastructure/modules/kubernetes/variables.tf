variable "name" {
  type = string
}

variable "environment" {
  type = string
  validation {
    condition     = contains(["staging", "production"], var.environment)
    error_message = "environment: staging | production"
  }
}

variable "folder_id" {
  type = string
}

variable "network_id" {
  type = string
}

variable "subnet_ids" {
  description = "Зона -> ID подсети"
  type        = map(string)
}

variable "sg_main_id" {
  type = string
}

variable "sg_master_id" {
  type = string
}

variable "sg_public_id" {
  type = string
}

variable "k8s_version" {
  type    = string
  default = "1.30"
}

variable "release_channel" {
  type    = string
  default = "STABLE"
}

variable "regional_master" {
  description = "Региональный мастер (3 зоны, SLA) — для production"
  type        = bool
  default     = false
}

variable "master_public_ip" {
  description = "Публичный адрес API (доступ всё равно ограничен security group)"
  type        = bool
  default     = true
}

variable "cluster_ipv4_range" {
  type    = string
  default = "10.112.0.0/16"
}

variable "service_ipv4_range" {
  type    = string
  default = "10.96.0.0/16"
}

variable "cpu_node" {
  type = object({
    platform_id = string
    cores       = number
    memory      = number
    disk_size   = number
    min         = number
    max         = number
  })
  default = {
    platform_id = "standard-v3"
    cores       = 4
    memory      = 8
    disk_size   = 64
    min         = 2
    max         = 10
  }
}

variable "gpu_node" {
  type = object({
    enabled     = bool
    platform_id = string
    cores       = number
    memory      = number
    gpus        = number
    zone        = string
    max         = number
    preemptible = bool
  })
  default = {
    enabled     = true
    platform_id = "standard-v3-t4" # NVIDIA Tesla T4
    cores       = 4
    memory      = 16
    gpus        = 1
    zone        = "ru-central1-a"
    max         = 2
    preemptible = true
  }
}

variable "labels" {
  type    = map(string)
  default = {}
}
