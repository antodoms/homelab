# State moves for the consolidation to one Talos VM per Proxmox server
# (docs/talos-consolidation.md). Resources are now keyed by hostname instead of
# list position, so adding or removing a node no longer shifts other nodes.
#
# Only nodes that stay are moved here. Retired nodes (talos-master-00/01/02,
# talos-worker-01) are removed from state by scripts/consolidate once their VM
# is shut down; until then a full `terraform plan` stops on prevent_destroy,
# which is intended.

moved {
  from = module.compute_master["hp-z-server-b"].proxmox_vm_qemu.talos["1"]
  to   = module.compute_master["hp-z-server-b"].proxmox_vm_qemu.talos["talos-worker-06"]
}
moved {
  from = module.compute_worker["hp-z-server-a"].proxmox_vm_qemu.talos["0"]
  to   = module.compute_master["hp-z-server-a"].proxmox_vm_qemu.talos["talos-worker-02"]
}
moved {
  from = module.compute_worker["hp-gpu"].proxmox_vm_qemu.talos["0"]
  to   = module.compute_master["hp-gpu"].proxmox_vm_qemu.talos["talos-worker-00"]
}

# The talos_machine_configuration_apply moves that were here are applied and
# were dropped when those resources left state (talosconfig.tf removed blocks).
