# Talos OS images, one per node (docs/talos-terraform.md).
#
# Each node lists its system extensions in config/vars/<account>.json
# ("talos_extensions", default none). Image Factory turns the list into a
# schematic ID, and the node's installer image is
# factory.talos.dev/installer/<schematic>:<talos_os_version>.
#
# talos_machine (talosconfig.tf) upgrades a node when that image changes: a new
# extension or a new talos_os_version reboots the node. Change one node per
# apply; `make apply` refuses a plan that would upgrade more than one.
#
# Known IDs: no extensions = 376567988ad3…, siderolabs/amdgpu alone = 74b14c6bce8d….

locals {
  talos_nodes = merge(
    { for n in local.master_nodes : n.hostname => n },
    { for n in local.worker_nodes : n.hostname => n },
  )

  talos_extensions = {
    for name, n in local.talos_nodes : name => sort(try(n.talos_extensions, []))
  }

  talos_installer_image = {
    for name, n in local.talos_nodes :
    name => "factory.talos.dev/installer/${talos_image_factory_schematic.node[name].id}:${local.talos_os_version}"
  }
}

resource "talos_image_factory_schematic" "node" {
  for_each = local.talos_extensions

  # Same YAML shape Image Factory documents. An empty list must become
  # `customization: {}` (the stock image), not an empty officialExtensions.
  schematic = yamlencode({
    customization = length(each.value) == 0 ? {} : {
      systemExtensions = {
        officialExtensions = each.value
      }
    }
  })
}
