resource "talos_machine_secrets" "this" {
  talos_version = local.talos_version
}

// see https://registry.terraform.io/providers/siderolabs/talos/0.5.0/docs/data-sources/client_configuration
data "talos_client_configuration" "this" {
  cluster_name         = var.account
  client_configuration = talos_machine_secrets.this.client_configuration
  endpoints            = [for node in local.master_nodes : node.address]
}

// see https://registry.terraform.io/providers/siderolabs/talos/latest/docs/resources/cluster_kubeconfig
resource "talos_cluster_kubeconfig" "this" {
  client_configuration = talos_machine_secrets.this.client_configuration
  endpoint             = local.master_nodes[0].address
  node                 = local.master_nodes[0].address

  depends_on = [
    talos_machine_bootstrap.this,
  ]
}

# talos_machine sends each node its machine config (as
# talos_machine_configuration_apply did) and also owns the installed OS image
# (talos-images.tf). See docs/talos-terraform.md before changing anything here.
#
# On create it only upgrades a node whose running Talos version or Image
# Factory schematic differs from `image`; `make apply` checks that before
# applying, so taking over the running nodes restarts nothing.
resource "talos_machine" "controller" {
  for_each              = { for n in local.master_nodes : n.hostname => n }
  client_configuration  = talos_machine_secrets.this.client_configuration
  machine_configuration = data.talos_machine_configuration.controller[each.key].machine_configuration
  node                  = each.value.address
  image                 = local.talos_installer_image[each.key]

  # Talos below v1.13 cordons and drains the node itself during an upgrade.
  # The provider's own drain needs a kubeconfig, and talos_cluster_kubeconfig
  # depends on these resources (a cycle). Revisit after the Talos upgrade.
  drain_on_upgrade = false

  timeouts = {
    update = "60m"
  }

  # Destroying a node is a separate, manual job (removed block, like below).
  lifecycle {
    prevent_destroy = true
  }
}

resource "talos_machine" "worker" {
  for_each              = { for n in local.worker_nodes : n.hostname => n }
  client_configuration  = talos_machine_secrets.this.client_configuration
  machine_configuration = data.talos_machine_configuration.worker[each.key].machine_configuration
  node                  = each.value.address
  image                 = local.talos_installer_image[each.key]

  drain_on_upgrade = false

  timeouts = {
    update = "60m"
  }

  lifecycle {
    prevent_destroy = true
  }
}

# The old config-only resources leave state without touching the nodes
# (destroy = false). talos_machine above takes over the same nodes.
removed {
  from = talos_machine_configuration_apply.controller
  lifecycle {
    destroy = false
  }
}

removed {
  from = talos_machine_configuration_apply.worker
  lifecycle {
    destroy = false
  }
}

// see https://registry.terraform.io/providers/siderolabs/talos/0.5.0/docs/resources/machine_bootstrap
// only bootstrap the 1st master node
resource "talos_machine_bootstrap" "this" {
  client_configuration = talos_machine_secrets.this.client_configuration
  endpoint             = local.master_nodes[0].address
  node                 = local.master_nodes[0].address

  depends_on = [
    talos_machine.controller,
  ]

  # The cluster was bootstrapped once; the first master changes as nodes are
  # replaced, and this must never be recreated (it would try to bootstrap
  # etcd again).
  lifecycle {
    ignore_changes = all
  }
}
