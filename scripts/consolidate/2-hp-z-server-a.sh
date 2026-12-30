#!/usr/bin/env bash
# Phase 2, hp-z-server-a: promote talos-worker-02 in place (pool disk kept,
# 16 cores), retire talos-master-01, then give talos-worker-02 72 GiB.
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
TALOS_EP_NODE=talos-worker-06

preflight 3
# Node addresses come from kubectl, not from this (public) repo.
WORKER_02_IP="$(node_ip talos-worker-02)"
MASTER_01_IP="$(node_ip talos-master-01)"

promote talos-worker-02 "$WORKER_02_IP" hp-z-server-a 302 --sockets 1 --cores 16

etcd_snapshot
retire_master talos-master-01 "$MASTER_01_IP" hp-z-server-a 201 \
  'module.compute_master["hp-z-server-a"].proxmox_vm_qemu.talos["0"]'

resize_memory talos-worker-02 "$WORKER_02_IP" hp-z-server-a 302 73728
wait_k8s_etcd 3 600
check_nodes_ready
wait_volumes_online 1800 || info "some volumes still rebuilding; phase 3 waits for them where it matters"
log "Phase 2 done. Next: scripts/consolidate/3-hp-gpu.sh"
