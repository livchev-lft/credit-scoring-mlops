variable "repo_root" {
  description = "Путь к корню репозитория (для monitoring/*.yaml и дашбордов)"
  type        = string
}

variable "grafana_admin_password" {
  type      = string
  sensitive = true
}

variable "telegram_bot_token" {
  description = "Токен бота для уведомлений Alertmanager (пусто = без Telegram)"
  type        = string
  sensitive   = true
  default     = ""
}

variable "prometheus_retention" {
  type    = string
  default = "15d"
}

variable "prometheus_storage" {
  type    = string
  default = "50Gi"
}

variable "loki_bucket" {
  type = string
}

variable "s3_access_key" {
  type      = string
  sensitive = true
}

variable "s3_secret_key" {
  type      = string
  sensitive = true
}

variable "chart_versions" {
  type = object({
    kube_prometheus_stack = string
    loki                  = string
    promtail              = string
    pushgateway           = string
  })
  default = {
    kube_prometheus_stack = "65.5.0"
    loki                  = "6.18.0"
    promtail              = "6.16.6"
    pushgateway           = "2.15.0"
  }
}
