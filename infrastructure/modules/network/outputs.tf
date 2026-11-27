output "network_id" {
  value = yandex_vpc_network.this.id
}

output "subnet_ids" {
  description = "Зона -> ID подсети"
  value       = { for zone, s in yandex_vpc_subnet.private : zone => s.id }
}

output "subnet_cidrs" {
  value = { for zone, s in yandex_vpc_subnet.private : zone => s.v4_cidr_blocks[0] }
}

output "sg_k8s_main_id" {
  value = yandex_vpc_security_group.k8s_main.id
}

output "sg_k8s_master_id" {
  value = yandex_vpc_security_group.k8s_master.id
}

output "sg_k8s_public_id" {
  value = yandex_vpc_security_group.k8s_public_services.id
}

output "sg_redis_id" {
  value = yandex_vpc_security_group.redis.id
}
