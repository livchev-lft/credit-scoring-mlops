variable "name" {
  type = string
}

variable "environment" {
  type = string
}

variable "folder_id" {
  type = string
}

variable "bucket_suffix" {
  description = "Суффикс для глобально уникальных имён бакетов (например, id каталога)"
  type        = string
}

variable "network_id" {
  type = string
}

variable "subnet_ids" {
  type = map(string)
}

variable "sg_redis_id" {
  type = string
}

variable "registry_push_cidrs" {
  description = "Откуда разрешён push в registry (пусто = без ограничений по IP)"
  type        = list(string)
  default     = []
}

variable "registry_pull_cidrs" {
  type    = list(string)
  default = []
}

variable "redis" {
  type = object({
    enabled   = bool
    preset    = string
    disk_size = number
    zones     = list(string)
  })
  default = {
    enabled   = true
    preset    = "hm3-c2-m8"
    disk_size = 16
    zones     = ["ru-central1-a"]
  }
}

variable "redis_password" {
  description = "Пароль Redis (передаётся через TF_VAR_redis_password из секретов CI)"
  type        = string
  sensitive   = true
  default     = null

  validation {
    condition     = var.redis_password == null || length(coalesce(var.redis_password, "")) >= 16
    error_message = "Пароль Redis должен быть не короче 16 символов."
  }
}

variable "labels" {
  type    = map(string)
  default = {}
}
