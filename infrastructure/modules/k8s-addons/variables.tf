variable "environment" {
  type = string
}

variable "ingress_static_ip" {
  description = "Зарезервированный публичный IP для NLB ingress-контроллера"
  type        = string
  default     = null
}

variable "enable_istio" {
  type    = bool
  default = true
}

variable "enable_seldon" {
  type    = bool
  default = false
}

variable "enable_gpu" {
  type    = bool
  default = true
}

variable "chart_versions" {
  type = object({
    ingress_nginx        = string
    cert_manager         = string
    istio                = string
    argo_rollouts        = string
    seldon_core          = string
    nvidia_device_plugin = string
  })
  default = {
    ingress_nginx        = "4.11.3"
    cert_manager         = "v1.16.1"
    istio                = "1.23.2"
    argo_rollouts        = "2.37.7"
    seldon_core          = "1.18.1"
    nvidia_device_plugin = "0.16.2"
  }
}
