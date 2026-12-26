# State moves for workers promoted to control plane (docs/talos-consolidation.md).
# Without these, Terraform would try to destroy the worker VM (blocked by
# prevent_destroy) and clone a brand-new control plane VM in its place.

# talos-worker-06 (VM 303, hp-z-server-b) -> control plane
moved {
  from = module.compute_worker["hp-z-server-b"].proxmox_vm_qemu.talos["0"]
  to   = module.compute_master["hp-z-server-b"].proxmox_vm_qemu.talos["1"]
}

# Its machine config is now rendered as controlplane. Talos refuses a machine
# type change on a running node, so apply only after the node has been reset
# into maintenance mode (runbook step 3); the apply then joins it to etcd.
moved {
  from = talos_machine_configuration_apply.worker[3]
  to   = talos_machine_configuration_apply.controller[3]
}
