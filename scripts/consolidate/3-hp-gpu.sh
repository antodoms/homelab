#!/usr/bin/env bash
# Phase 3, hp-gpu: retire talos-worker-01, promote talos-worker-00 in place
# (24 cores as 2 sockets x 12, NUMA), retire talos-master-00, give
# talos-worker-00 144 GiB, then let Terraform drop pool-on-talos-worker-01
# and check that a full plan is clean.
#
# Each time a storage node goes down (worker-01 for good, worker-00 for the
# wipe and again for the memory change) the script first waits until every
# volume is fully rebuilt (VOLUME_WAIT_HOURS, default 8), so no volume is ever
# down to its last copy. Pools after worker-01 is gone: 3 x 199.8 GiB, and every
# 3-replica volume needs a copy on each of the 3.
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
TALOS_EP_NODE=talos-worker-06

preflight 3
# Node addresses come from kubectl, not from this (public) repo.
WORKER_01_IP="$(node_ip talos-worker-01)"
WORKER_00_IP="$(node_ip talos-worker-00)"
MASTER_00_IP="$(node_ip talos-master-00)"

retire_worker talos-worker-01 "$WORKER_01_IP" hp-gpu 301 \
  'module.compute_worker["hp-gpu"].proxmox_vm_qemu.talos["1"]'

promote talos-worker-00 "$WORKER_00_IP" hp-gpu 300 --sockets 2 --cores 12 --numa 1

etcd_snapshot
retire_master talos-master-00 "$MASTER_00_IP" hp-gpu 200 \
  'module.compute_master["hp-gpu"].proxmox_vm_qemu.talos["0"]'

resize_memory talos-worker-00 "$WORKER_00_IP" hp-gpu 300 147456
wait_k8s_etcd 3 600
check_nodes_ready

log "Point Terraform's kubeconfig at talos-worker-06 (master-00 is gone)"
tf_apply_targets 'talos_cluster_kubeconfig.this'

log "Update the ArgoCD bootstrap (removes pool-on-talos-worker-01)"
tf_apply_targets 'kubectl_manifest.bootstrap'
i=0
while kubectl -n openebs get diskpool pool-on-talos-worker-01 >/dev/null 2>&1; do
  i=$((i+10))
  if [ "$i" -ge 300 ]; then
    confirm "pool-on-talos-worker-01 is stuck deleting (its node is gone). Remove its finalizer?"
    kubectl -n openebs patch diskpool pool-on-talos-worker-01 --type merge -p '{"metadata":{"finalizers":null}}' >&2
    break
  fi
  sleep 10
done
ok "pool-on-talos-worker-01 gone"

log "Full Terraform plan (should show no VM changes)"
tf_apply_targets
wait_volumes_online 3600 || info "some volumes still rebuilding; check with kubectl mayastor or /v0/volumes"
log "Consolidation done: one Talos VM per server. Old VMs 200, 201, 202 and 301 are stopped; delete them in Proxmox when you're happy."
