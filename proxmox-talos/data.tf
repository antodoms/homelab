data "sops_file" "secrets" {
  source_file = "../config/secrets/${var.account}.enc.yaml"
}

data "local_file" "config_file" {
  filename = "../config/vars/${var.account}.json"
}

locals {
    proxmox_url = try(data.sops_file.secrets.data["proxmox_url"], var.proxmox_api_url)
    proxmox_username = try(data.sops_file.secrets.data["proxmox_username"], var.proxmox_api_username)
    proxmox_password = try(data.sops_file.secrets.data["proxmox_password"], var.proxmox_api_password)
    proxmox_nodename = try(data.sops_file.secrets.data["proxmox_nodename"], var.proxmox_node)

    proxmox_bridge = try(data.sops_file.secrets.data["proxmox_bridge"], var.proxmox_bridge)
    proxmox_local_storage = try(data.sops_file.secrets.data["proxmox_local_storage"], var.proxmox_local_storage)
    proxmox_external_storage = try(data.sops_file.secrets.data["proxmox_external_storage"], var.proxmox_external_storage)

    config = jsondecode(data.local_file.config_file.content)
    kubernetes_version = try(local.config["kubernetes_version"], var.kubernetes_version)
    talos_version = try(local.config["talos_version"], var.talos_version)
    # Installed Talos OS version (the installer image tag). talos_version above
    # is the machine config contract; changing it regenerates every node's
    # config, so it is a separate step. Bump this one to upgrade the OS
    # (docs/talos-terraform.md).
    talos_os_version = try(local.config["talos_os_version"], local.talos_version)

    # Network addresses are not kept in Git (the repo is public). They live in
    # the SOPS file under `network:` (see docs/network-addresses.md). The
    # config JSON and variables are only fallbacks for other setups. They are
    # not secrets, so nonsensitive() keeps plans readable and lets them feed
    # for_each like before.
    sops = data.sops_file.secrets.data

    # coalesce() fails the plan when a value is set nowhere, rather than
    # passing null on to the machine configs.
    gateway_ip = coalesce(try(nonsensitive(local.sops["network.gateway_ip"]), null), try(local.config["gateway_ip"], null), var.gateway_ip)
    cluster_vip = coalesce(try(nonsensitive(local.sops["network.cluster_vip"]), null), try(local.config["cluster_vip"], null), var.cluster_vip)
    cluster_endpoint = coalesce(try(local.config["cluster_endpoint"], null), var.cluster_endpoint, "https://${local.cluster_vip}:6443")
    cluster_lb_ip_range = coalesce(try(nonsensitive(local.sops["network.cluster_lb_ip_range"]), null), try(local.config["cluster_lb_ip_range"], null), var.cluster_lb_ip_range)

    # Each node's address comes from network.node_addresses.<hostname>; a node
    # missing there (and in the JSON) fails the plan instead of changing IPs.
    master_nodes = [for n in try(local.config["master_nodes"], var.master_nodes) : merge(n, {
        address = try(nonsensitive(local.sops["network.node_addresses.${n.hostname}"]), n.address)
    })]
    worker_nodes = [for n in try(local.config["worker_nodes"], var.worker_nodes) : merge(n, {
        address = try(nonsensitive(local.sops["network.node_addresses.${n.hostname}"]), n.address)
    })]

    nfs_server_ip = coalesce(try(nonsensitive(local.sops["network.nfs_server"]), null), try(local.config["nfs_server"]["address"], null))
    media_server_nfs_path = try(local.config["nfs_server"]["media_server_path"])
}
