#!/usr/bin/env bash
# Phase 1, hp-z-server-b: talos-worker-06 is already a control plane node.
# Records moved.tf in the Terraform state (once, state only), retires
# talos-master-02, then gives talos-worker-06 its final 48 GiB.
# Run from the repo root on main after the consolidation PR is merged:
#   scripts/consolidate/1-hp-z-server-b.sh
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
TALOS_EP_NODE=talos-worker-06

preflight 4
# Node addresses come from kubectl, not from this (public) repo.
MASTER_02_IP="$(node_ip talos-master-02)"
WORKER_06_IP="$(node_ip talos-worker-06)"
[ "$(ms_etcd_started talos-master-02)" = "3" ] || die "Mayastor etcd does not have 3 started members (openebs-etcd-2 on talos-worker-06?)"
ok "Mayastor etcd has 3 members"

retire_master talos-master-02 "$MASTER_02_IP" hp-z-server-b 202 \
  'module.compute_master["hp-z-server-b"].proxmox_vm_qemu.talos["0"]'

resize_memory talos-worker-06 "$WORKER_06_IP" hp-z-server-b 303 49152
wait_k8s_etcd 3 600
check_nodes_ready
wait_volumes_online 1800 || info "some volumes still rebuilding; phase 2 waits for them where it matters"
log "Phase 1 done. Next: scripts/consolidate/2-hp-z-server-a.sh"
