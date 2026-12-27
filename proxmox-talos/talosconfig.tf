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

resource "talos_machine_configuration_apply" "controller" {
  for_each                    = { for n in local.master_nodes : n.hostname => n }
  client_configuration        = talos_machine_secrets.this.client_configuration
  machine_configuration_input = data.talos_machine_configuration.controller[each.key].machine_configuration
  node                        = each.value.address
}

resource "talos_machine_configuration_apply" "worker" {
  for_each                    = { for n in local.worker_nodes : n.hostname => n }
  client_configuration        = talos_machine_secrets.this.client_configuration
  machine_configuration_input = data.talos_machine_configuration.worker[each.key].machine_configuration
  node                        = each.value.address
}

// see https://registry.terraform.io/providers/siderolabs/talos/0.5.0/docs/resources/machine_bootstrap
// only bootstrap the 1st master node
resource "talos_machine_bootstrap" "this" {
  client_configuration = talos_machine_secrets.this.client_configuration
  endpoint             = local.master_nodes[0].address
  node                 = local.master_nodes[0].address

  depends_on = [
    talos_machine_configuration_apply.controller,
  ]

  # The cluster was bootstrapped once; the first master changes as nodes are
  # replaced, and this must never be recreated (it would try to bootstrap
  # etcd again).
  lifecycle {
    ignore_changes = all
  }
}
