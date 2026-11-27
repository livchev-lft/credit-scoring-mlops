variable "name" {
  description = "Префикс имён ресурсов"
  type        = string
}

variable "environment" {
  type = string
}

variable "subnets" {
  description = "Зона -> CIDR приватной подсети"
  type        = map(string)
  default = {
    "ru-central1-a" = "10.10.0.0/20"
    "ru-central1-b" = "10.10.16.0/20"
    "ru-central1-d" = "10.10.32.0/20"
  }
}

variable "cluster_ipv4_range" {
  type    = string
  default = "10.112.0.0/16"
}

variable "service_ipv4_range" {
  type    = string
  default = "10.96.0.0/16"
}

variable "master_allowed_cidrs" {
  description = "Кому разрешён доступ к Kubernetes API (CI, VPN). Не используйте 0.0.0.0/0 в production."
  type        = list(string)

  validation {
    condition     = length(var.master_allowed_cidrs) > 0
    error_message = "Укажите хотя бы один CIDR для доступа к API мастера."
  }
}

variable "ingress_allowed_cidrs" {
  type    = list(string)
  default = ["0.0.0.0/0"]
}

variable "labels" {
  type    = map(string)
  default = {}
}
