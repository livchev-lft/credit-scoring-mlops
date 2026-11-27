variable "environment" {
  type = string
}

variable "folder_id" {
  type = string
}

variable "repo_root" {
  type = string
}

variable "subnets" {
  type = map(string)
}

variable "master_allowed_cidrs" {
  type = list(string)
}

variable "ingress_allowed_cidrs" {
  type    = list(string)
  default = ["0.0.0.0/0"]
}

variable "k8s_version" {
  type    = string
  default = "1.30"
}

variable "regional_master" {
  type    = bool
  default = false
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
}

variable "redis" {
  type = object({
    enabled   = bool
    preset    = string
    disk_size = number
    zones     = list(string)
  })
}

variable "redis_password" {
  type      = string
  sensitive = true
  default   = null
}

variable "grafana_admin_password" {
  type      = string
  sensitive = true
}

variable "telegram_bot_token" {
  type      = string
  sensitive = true
  default   = ""
}

variable "enable_istio" {
  type    = bool
  default = true
}

variable "enable_seldon" {
  type    = bool
  default = false
}
