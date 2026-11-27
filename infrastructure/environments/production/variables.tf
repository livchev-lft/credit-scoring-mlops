variable "cloud_id" {
  type = string
}

variable "folder_id" {
  type = string
}

variable "subnets" {
  type = map(string)
  default = {
    "ru-central1-a" = "10.30.0.0/20"
    "ru-central1-b" = "10.30.16.0/20"
    "ru-central1-d" = "10.30.32.0/20"
  }
}

variable "master_allowed_cidrs" {
  description = "CIDR CI-раннеров и VPN"
  type        = list(string)
}

variable "redis_password" {
  type      = string
  sensitive = true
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
