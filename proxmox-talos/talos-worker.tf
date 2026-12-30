data "talos_machine_configuration" "worker" {
  for_each = { for n in local.worker_nodes : n.hostname => n }
  cluster_name       = local.cluster_name
  cluster_endpoint   = local.cluster_endpoint
  machine_secrets    = talos_machine_secrets.this.machine_secrets
  machine_type       = "worker"
  talos_version      = local.talos_version
  kubernetes_version = local.kubernetes_version
  examples           = false
  docs               = false
  config_patches = [
    yamlencode(local.common_machine_config),
    yamlencode(local.storage_node_machine_config),
    yamlencode({
      machine = {
        install = {
          # Talos lives on scsi0 (/dev/sda). /dev/sdb is the Mayastor pool disk
          # and must never be the install target (upgrades write to this disk).
          disk = "/dev/sda"
        }
        network = {
          hostname = each.value.hostname
          nameservers = [
            local.gateway_ip
          ]
          interfaces = [
            {
              interface = "eth0"
              dhcp      = false
              addresses = [
                "${each.value.address}/24"
              ]
            }
          ]
        }
      }
    }),
  ]
}