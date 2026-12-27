#!/usr/bin/env bash
# Phase 1, hp-z-server-b: talos-worker-06 is already a control plane node.
# Retire talos-master-02, then give talos-worker-06 its final 48 GiB.
# Run from the repo root on main after the consolidation PR is merged:
#   scripts/consolidate/1-hp-z-server-b.sh
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
TALOS_EP=10.30.0.26

preflight 4
[ "$(ms_etcd_started talos-master-02)" = "3" ] || die "Mayastor etcd does not have 3 started members (openebs-etcd-2 on talos-worker-06?)"
ok "Mayastor etcd has 3 members"

log "Point Terraform's kubeconfig at talos-worker-06 (master-00 goes later)"
tf_apply_targets 'talos_cluster_kubeconfig.this'

retire_master talos-master-02 10.30.0.12 hp-z-server-b 202 \
  'module.compute_master["hp-z-server-b"].proxmox_vm_qemu.talos["0"]' \
  'talos_machine_configuration_apply.controller[2]'

resize_memory talos-worker-06 10.30.0.26 hp-z-server-b 303 49152
wait_k8s_etcd 3 600
check_nodes_ready
wait_volumes_online 1800 || info "some volumes still rebuilding; phase 2 waits for them where it matters"
log "Phase 1 done. Next: scripts/consolidate/2-hp-z-server-a.sh"
