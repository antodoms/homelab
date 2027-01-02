#!/usr/bin/env bash
# Move Mayastor off the NAS onto a local disk per server
# (docs/storage-local-disks.md). Run from proxmox-talos via make:
#
#   make storage-disks NODES="talos-worker-00 talos-worker-02"
#       attach a new local disk (scsi2) to each VM, live
#   make storage-move NODE=talos-worker-00
#       move that node's replicas from pool-on-<node> (NAS) to pool-local-<node>
#   make storage-retire-nas
#       after retireNasPools: true is merged, detach the NAS disks (scsi1)
#       and delete them
#
# Nothing here reboots or stops a node. Every step that removes something
# asks for a typed "yes" first.
# shellcheck source=../consolidate/lib.sh
source "$(dirname "$0")/../consolidate/lib.sh"

CONFIG="$REPO_ROOT/config/vars/homelab.json"
DISK_GB="${DISK_GB:-400}"          # size of the new local disk, GiB
LOCAL_STORAGE="${LOCAL_STORAGE:-storage}"   # Proxmox storage for it
VOLUME_WAIT_HOURS="${VOLUME_WAIT_HOURS:-8}" # per volume rebuild wait
CORDON_LABEL="storage-move"
BYID="/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"

node_field() { # hostname field
  jq -er --arg n "$1" --arg f "$2" '.master_nodes[] | select(.hostname == $n) | .[$f]' "$CONFIG" \
    || die "$1 is not a node in config/vars/homelab.json"
}
storage_nodes() { jq -r '.master_nodes[] | select(.storage == true) | .hostname' "$CONFIG"; }

# ZFS pool health on a Proxmox host, read from the host PVE_SSH points at.
zpool_health() { # host pool
  ssh -o BatchMode=yes -o ConnectTimeout=10 "$PVE_SSH" \
    "ssh -o BatchMode=yes $1 zpool list -H -o health $2" 2>/dev/null
}

check_zpool() { # host
  local h
  h="$(zpool_health "$1" "$LOCAL_STORAGE")" || die "can't read the ZFS pool $LOCAL_STORAGE on $1"
  if [ "$h" != "ONLINE" ]; then
    [ "${ALLOW_DEGRADED:-}" = "1" ] \
      || die "ZFS pool $LOCAL_STORAGE on $1 is $h (no redundancy). Repair it first (docs/storage-local-disks.md), or rerun with ALLOW_DEGRADED=1."
    info "ZFS pool $LOCAL_STORAGE on $1 is $h; going on because ALLOW_DEGRADED=1"
  else
    ok "ZFS pool $LOCAL_STORAGE on $1 is ONLINE"
  fi
}

basic_checks() {
  need kubectl talosctl terraform jq ssh curl
  [ -n "$PVE_SSH" ] || need sops
  kubectl get --raw /readyz --request-timeout=15s >/dev/null 2>&1 \
    || die "kubectl can't reach the cluster from $(pwd). Run this from proxmox-talos (make storage-...)."
  ok "kubectl reaches the cluster"
  check_pve
  setup_talosconfig
  # setup_talosconfig set an EXIT trap; extend it to drop our node cordon too.
  trap 'rm -f "$TC_FILE"; uncordon_ms_node_quiet; [ -n "${PF_PID:-}" ] && kill "$PF_PID" 2>/dev/null || true' EXIT
  check_nodes_ready
  mayastor_api
}

# --- Mayastor REST ---------------------------------------------------------

ms() { # method path [json body]
  mayastor_api
  if [ -n "${3:-}" ]; then
    curl -sf -X "$1" -H 'Content-Type: application/json' -d "$3" "$MS_API$2"
  else
    curl -sf -X "$1" "$MS_API$2"
  fi
}

CORDONED_NODES=""
cordon_ms_node() {
  ms PUT "/nodes/$1/cordon/$CORDON_LABEL" >/dev/null || die "could not cordon Mayastor node $1"
  CORDONED_NODES="$CORDONED_NODES $1"
}
uncordon_ms_node() {
  ms DELETE "/nodes/$1/cordon/$CORDON_LABEL" >/dev/null || die "could not uncordon Mayastor node $1 (run: kubectl mayastor uncordon node $1 $CORDON_LABEL)"
  CORDONED_NODES="$(printf '%s\n' $CORDONED_NODES | grep -vxF "$1" | tr '\n' ' ' || true)"
}
uncordon_ms_node_quiet() {
  local n
  for n in $CORDONED_NODES; do
    curl -sf -X DELETE "$MS_API/nodes/$n/cordon/$CORDON_LABEL" >/dev/null 2>&1 \
      || printf 'Mayastor node %s may still be cordoned: kubectl mayastor uncordon node %s %s\n' "$n" "$n" "$CORDON_LABEL" >&2
  done
}

# Nodes that hold a copy of volume $1, one per line.
copy_nodes() { volume_json "$1" | jq -r '[.state.replica_topology // {} | to_entries[] | .value.node] | unique[]'; }

volume_json() { ms GET "/volumes/$1"; }
replicas_on_pool() { ms GET "/replicas" | jq --arg p "$1" '[.[] | select(.pool == $p)] | length'; }

pool_free_gib() { ms GET "/pools/$1" | jq '((.state.capacity - .state.used) / 1073741824) | floor'; }

wait_volume_online() { # uuid
  local u="$1" i=0 limit st
  limit=$(( VOLUME_WAIT_HOURS * 3600 ))
  while :; do
    st="$(volume_json "$u" | jq -r '.state.status + " " + ([.state.replica_topology // {} | to_entries[] | .value | select(.["rebuild-progress"] != null) | "\(.node) \(.["rebuild-progress"])%"] | join(", "))')"
    case "$st" in Online*) ok "volume ${u:0:8} Online"; return 0 ;; esac
    [ $((i % 300)) -eq 0 ] && info "$(date +%H:%M) volume ${u:0:8}: $st"
    i=$((i+15))
    [ "$i" -lt "$limit" ] || die "volume ${u:0:8} not Online after ${VOLUME_WAIT_HOURS}h ($st). Rerun the same make command later; it picks up where it stopped."
    sleep 15
  done
}

wait_replica_count() { # uuid count
  local i=0
  until [ "$(volume_json "$1" | jq '[.state.replica_topology // {} | keys[]] | length')" = "$2" ]; do
    i=$((i+5)); [ "$i" -lt 300 ] || die "volume ${1:0:8} did not reach $2 replicas"
    sleep 5
  done
}

set_replicas() { # uuid n
  ms PUT "/volumes/$1/replica_count/$2" >/dev/null || die "could not set volume ${1:0:8} to $2 replicas"
  wait_replica_count "$1" "$2"
}

# --- make storage-disks ----------------------------------------------------

cmd_disks() {
  [ "$#" -gt 0 ] || die "give the nodes: make storage-disks NODES=\"talos-worker-00 talos-worker-02\""
  basic_checks
  local n host vmid ip cfg
  for n in "$@"; do
    host="$(node_field "$n" node)"; vmid="$(node_field "$n" vm_id)"; ip="$(node_ip "$n")"
    log "Local disk for $n (VM $vmid on $host)"
    check_zpool "$host"
    cfg="$(pve get "/nodes/$host/qemu/$vmid/config" --output-format json 2>/dev/null | grep '^{')"
    if echo "$cfg" | jq -e '.scsi2' >/dev/null; then
      ok "scsi2 already attached: $(echo "$cfg" | jq -r .scsi2)"
    else
      confirm "Attach a new ${DISK_GB}G disk from $LOCAL_STORAGE on $host to VM $vmid as scsi2 (live, no reboot)?"
      vm_set "$host" "$vmid" --scsi2 "$LOCAL_STORAGE:$DISK_GB,iothread=1,discard=on,ssd=1,backup=0"
      if pve get "/nodes/$host/qemu/$vmid/pending" --output-format json 2>/dev/null | grep '^\[' \
          | jq -e '.[] | select(.key == "scsi2") | .pending' >/dev/null; then
        die "Proxmox queued scsi2 for the next VM start instead of hot-plugging it (VM hotplug option lacks 'disk'). Don't restart the VM by hand; tell Claude."
      fi
      ok "scsi2 attached"
    fi
    local i=0
    until tctl -n "$ip" ls /dev/disk/by-id 2>/dev/null | grep -F "$(basename "$BYID")" >/dev/null; do
      i=$((i+5)); [ "$i" -lt 120 ] || die "$n does not show $BYID"
      sleep 5
    done
    ok "$n sees $BYID"
  done
  log "Disks attached. Next: merge the PR (or a PR adding these nodes to openebs.localPoolNodes in chart/values.yaml), wait for pool-local-<node> to be Online, then make storage-move NODE=<node>."
}

# --- make storage-move -----------------------------------------------------

cmd_move() {
  local node="${1:-}"
  [ -n "$node" ] || die "give the node: make storage-move NODE=talos-worker-00"
  local old="pool-on-$node" new="pool-local-$node" host n total
  host="$(node_field "$node" node)"
  basic_checks
  log "Move Mayastor replicas on $node from $old (NAS) to $new (local)"
  check_zpool "$host"
  ms GET "/pools/$new" | jq -e '.state.status == "Online"' >/dev/null \
    || die "$new is not Online yet (is the PR merged and the disk attached?)"
  ok "$new Online, $(pool_free_gib "$new") GiB free"
  ms GET "/pools/$old" >/dev/null || die "$old not found"
  total="$(storage_nodes | wc -l | tr -d ' ')"

  log "Waiting until every volume is Online before starting"
  wait_volumes_online $(( VOLUME_WAIT_HOURS * 3600 )) || die "some volumes are not Online"

  log "Cordon $old so no new replicas land on it (existing ones stay until moved)"
  ms PUT "/pools/$old/cordon" '{"replicas":true,"snapshots":true,"restores":true,"import":false}' >/dev/null \
    || die "could not cordon $old"
  ok "$old cordoned"

  local skipped="" vols u v nrep target size free tries
  while :; do
    vols="$(volumes_json | jq -r --arg p "$old" --arg skip "$skipped" '($skip | split(" ")) as $s | .entries[]
      | select([.state.replica_topology // {} | to_entries[] | .value.pool] | index($p))
      | select(.spec.uuid as $u | $s | index($u) | not) | .spec.uuid')"
    [ -n "$vols" ] || break
    u="$(printf '%s\n' "$vols" | head -1)"
    v="$(volume_json "$u")"
    nrep="$(echo "$v" | jq -r .spec.num_replicas)"
    target="$(echo "$v" | jq -r '.state.target.node // empty')"
    size="$(echo "$v" | jq -r '(.spec.size / 1073741824) | ceil')"
    log "Volume ${u:0:8} (${size} GiB, $nrep replicas, $(printf '%s\n' "$vols" | wc -l | tr -d ' ') left on $old)"
    if [ -z "$target" ]; then
      info "not in use by any pod (no target), so a new copy would not be rebuilt now; skipped"
      skipped="$skipped $u"; continue
    fi
    free="$(pool_free_gib "$new")"
    [ "$free" -ge "$size" ] || die "$new has $free GiB free, volume ${u:0:8} needs $size"
    [ "$(echo "$v" | jq -r .state.status)" = "Online" ] || wait_volume_online "$u"

    tries=0
    while [ "$(volume_json "$u" | jq --arg p "$old" '[.state.replica_topology // {} | to_entries[] | select(.value.pool == $p)] | length')" -gt 0 ]; do
      tries=$((tries+1)); [ "$tries" -le 3 ] || die "volume ${u:0:8}: its copy on $old was not removed after 3 tries"
      if [ "$nrep" -lt "$total" ]; then
        # Fewer copies than nodes (for example a 2-copy volume on
        # worker-02 and worker-06). Keep the copies on the same nodes and
        # never go below $nrep: add a spare copy on a node without one,
        # remove the copy on $node, add it back on $new, then drop the spare.
        local before spare others o
        before="$(copy_nodes "$u")"
        info "copies on: $(echo $before); adding a spare copy first"
        set_replicas "$u" $((nrep+1))
        wait_volume_online "$u"
        spare="$(copy_nodes "$u" | grep -vxF "$before" | head -1)"
        [ -n "$spare" ] || die "volume ${u:0:8}: could not tell where the spare copy went"
        info "spare copy on $spare; removing the copy on $node"
        cordon_ms_node "$node"
        set_replicas "$u" "$nrep"
        uncordon_ms_node "$node"
        # Only $node may take the next copy: cordon every other node without one.
        others="$(storage_nodes | grep -vxF "$node" | grep -vxF "$(copy_nodes "$u")" || true)"
        for o in $others; do cordon_ms_node "$o"; done
        info "adding the copy back on $new"
        set_replicas "$u" $((nrep+1))
        for o in $others; do uncordon_ms_node "$o"; done
        wait_volume_online "$u"
        if [ "$spare" != "$node" ] && ! echo "$before" | grep -qxF "$spare"; then
          info "removing the spare copy on $spare"
          cordon_ms_node "$spare"
          set_replicas "$u" "$nrep"
          uncordon_ms_node "$spare"
        else
          set_replicas "$u" "$nrep"
        fi
      else
        # Every node has a copy: remove the one on $node (Mayastor removes
        # copies on cordoned nodes first), then add one back. The only node
        # without a copy is then $node, and its only uncordoned pool is $new.
        info "removing the copy on $node, then adding it back on $new"
        cordon_ms_node "$node"
        set_replicas "$u" $((nrep-1))
        uncordon_ms_node "$node"
        set_replicas "$u" "$nrep"
        wait_volume_online "$u"
      fi
    done
    wait_volume_online "$u"
    ok "volume ${u:0:8} has no copy on $old"
  done

  n="$(replicas_on_pool "$old")"
  if [ -n "$skipped" ]; then
    info "Volumes skipped because no pod uses them right now:"
    for u in $skipped; do info "  $u"; done
    info "Start the app that owns each (or delete the volume if unused), then run this again."
  fi
  if [ "$n" = "0" ]; then
    ok "$old is empty. $node's data is now on its local disk."
  else
    info "$old still holds $n replica(s)."
  fi
}

# --- make storage-retire-nas -----------------------------------------------

cmd_retire_nas() {
  basic_checks
  local n host vmid vol unused key
  for n in $(storage_nodes); do
    host="$(node_field "$n" node)"; vmid="$(node_field "$n" vm_id)"
    log "$n: detach the NAS disk"
    if kubectl -n openebs get diskpool "pool-on-$n" >/dev/null 2>&1; then
      die "pool-on-$n still exists. Merge retireNasPools: true first and wait for ArgoCD to remove it."
    fi
    ms GET "/pools/pool-on-$n" >/dev/null 2>&1 && die "Mayastor still has pool-on-$n; wait for it to go"
    ok "pool-on-$n is gone"
    vol="$(pve get "/nodes/$host/qemu/$vmid/config" --output-format json 2>/dev/null | grep '^{' | jq -r '.scsi1 // empty' | cut -d, -f1)"
    if [ -z "$vol" ]; then ok "VM $vmid has no scsi1"; continue; fi
    case "$vol" in asustorNAS:*) ;; *) die "VM $vmid scsi1 is $vol, not on asustorNAS; leaving it alone";; esac
    confirm "Detach $vol (scsi1) from VM $vmid on $host? It stays on the NAS as an unused disk."
    vm_set "$host" "$vmid" --delete scsi1
    ok "detached"
  done
  for n in $(storage_nodes); do
    host="$(node_field "$n" node)"; vmid="$(node_field "$n" vm_id)"
    unused="$(pve get "/nodes/$host/qemu/$vmid/config" --output-format json 2>/dev/null | grep '^{' \
      | jq -r 'to_entries[] | select((.key | startswith("unused")) and (.value | startswith("asustorNAS:"))) | "\(.key) \(.value)"')"
    [ -n "$unused" ] || continue
    while read -r key vol; do
      confirm "Delete $vol ($key of VM $vmid) from the NAS for good? No pool uses it any more."
      # Removing an unusedN entry destroys the disk behind it.
      vm_set "$host" "$vmid" --delete "$key"
      ok "deleted $vol"
    done <<EOF_UNUSED
$unused
EOF_UNUSED
  done
  log "Done: Mayastor runs only on the local disks."
}

case "${1:-}" in
  disks) shift; cmd_disks "$@" ;;
  move) shift; cmd_move "$@" ;;
  retire-nas) shift; cmd_retire_nas ;;
  *) die "usage: $0 disks <node>... | move <node> | retire-nas" ;;
esac
