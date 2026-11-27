# VPC: сеть, приватные подсети в трёх зонах, NAT-шлюз для исходящего трафика нод
# и security groups для кластера, нод и балансировщика.

resource "yandex_vpc_network" "this" {
  name        = "${var.name}-vpc"
  description = "Credit scoring ${var.environment} network"
  labels      = var.labels
}

resource "yandex_vpc_gateway" "nat" {
  name = "${var.name}-nat"
  shared_egress_gateway {}
}

resource "yandex_vpc_route_table" "private" {
  name       = "${var.name}-private-rt"
  network_id = yandex_vpc_network.this.id

  static_route {
    destination_prefix = "0.0.0.0/0"
    gateway_id         = yandex_vpc_gateway.nat.id
  }
}

resource "yandex_vpc_subnet" "private" {
  for_each = var.subnets

  name           = "${var.name}-${each.key}"
  zone           = each.key
  network_id     = yandex_vpc_network.this.id
  v4_cidr_blocks = [each.value]
  route_table_id = yandex_vpc_route_table.private.id
  labels         = var.labels
}

# --- Security groups -----------------------------------------------------------

# Общая группа кластера: служебный трафик мастер <-> ноды, ноды <-> ноды, health checks NLB
resource "yandex_vpc_security_group" "k8s_main" {
  name        = "${var.name}-k8s-main"
  network_id  = yandex_vpc_network.this.id
  description = "Служебный трафик кластера Managed Kubernetes"

  ingress {
    protocol          = "TCP"
    description       = "Health checks сетевого балансировщика"
    predefined_target = "loadbalancer_healthchecks"
    from_port         = 0
    to_port           = 65535
  }
  ingress {
    protocol          = "ANY"
    description       = "Мастер <-> ноды, ноды <-> ноды внутри группы"
    predefined_target = "self_security_group"
    from_port         = 0
    to_port           = 65535
  }
  ingress {
    protocol       = "ANY"
    description    = "Pod-to-pod и service-to-service"
    v4_cidr_blocks = concat(values(var.subnets), [var.cluster_ipv4_range, var.service_ipv4_range])
    from_port      = 0
    to_port        = 65535
  }
  ingress {
    protocol       = "ICMP"
    description    = "Диагностика (path MTU) из внутренних подсетей"
    v4_cidr_blocks = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
  }
  egress {
    protocol       = "ANY"
    description    = "Исходящий трафик (образы, пакеты, Object Storage)"
    v4_cidr_blocks = ["0.0.0.0/0"]
    from_port      = 0
    to_port        = 65535
  }
}

# Доступ к API мастера — только с доверенных адресов (CI runner, VPN офиса)
resource "yandex_vpc_security_group" "k8s_master" {
  name       = "${var.name}-k8s-master"
  network_id = yandex_vpc_network.this.id

  ingress {
    protocol       = "TCP"
    description    = "Kubernetes API"
    v4_cidr_blocks = var.master_allowed_cidrs
    port           = 443
  }
  ingress {
    protocol       = "TCP"
    description    = "Kubernetes API (legacy port)"
    v4_cidr_blocks = var.master_allowed_cidrs
    port           = 6443
  }
}

# Публичный вход в ingress-controller (через NLB): только HTTP/HTTPS
resource "yandex_vpc_security_group" "k8s_public_services" {
  name       = "${var.name}-k8s-public"
  network_id = yandex_vpc_network.this.id

  ingress {
    protocol       = "TCP"
    description    = "HTTPS"
    v4_cidr_blocks = var.ingress_allowed_cidrs
    port           = 443
  }
  ingress {
    protocol       = "TCP"
    description    = "HTTP (редирект на HTTPS)"
    v4_cidr_blocks = var.ingress_allowed_cidrs
    port           = 80
  }
  ingress {
    protocol       = "TCP"
    description    = "NodePort-диапазон для NLB"
    v4_cidr_blocks = var.ingress_allowed_cidrs
    from_port      = 30000
    to_port        = 32767
  }
}

# Managed Redis: доступ только из подсетей кластера
resource "yandex_vpc_security_group" "redis" {
  name       = "${var.name}-redis"
  network_id = yandex_vpc_network.this.id

  ingress {
    protocol       = "TCP"
    description    = "Redis TLS"
    v4_cidr_blocks = concat(values(var.subnets), [var.cluster_ipv4_range])
    port           = 6380
  }
  ingress {
    protocol       = "TCP"
    description    = "Redis Sentinel"
    v4_cidr_blocks = concat(values(var.subnets), [var.cluster_ipv4_range])
    port           = 26379
  }
}
