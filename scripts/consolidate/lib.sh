#!/usr/bin/env bash
# Shared helpers for the Talos consolidation scripts (docs/talos-consolidation.md).
# Run the phase scripts from the repo root on a machine with kubectl, talosctl,
# terraform, jq and ssh access to a Proxmox node. They stop on any failed check
# and ask for a typed "yes" before every wipe, etcd member change and apply.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TF_DIR="$REPO_ROOT/proxmox-talos"

# No addresses are kept in this repo (it is public); they are looked up at run
# time. Set PVE_SSH / TALOS_EP to override.
# Any Proxmox node: pvesh can address every node in the cluster from one.
# Default: root@ the host in proxmox_url from the SOPS secrets (check_pve).
PVE_SSH="${PVE_SSH:-}"
# Talos API endpoint used for talosctl; must be a control plane node that stays
# up for the whole phase. Default: the InternalIP of TALOS_EP_NODE
# (setup_talosconfig). Each phase script sets TALOS_EP_NODE.
TALOS_EP="${TALOS_EP:-}"
TALOS_EP_NODE="${TALOS_EP_NODE:-talos-worker-06}"
RETIRED_APPLY=(
  'talos_machine_configuration_apply.controller[0]'
  'talos_machine_configuration_apply.controller[1]'
  'talos_machine_configuration_apply.controller[2]'
  'talos_machine_configuration_apply.worker[1]'
)
# Same as the Makefile's ACCOUNT default (config/vars/homelab.json).
export TF_VAR_account="${TF_VAR_account:-homelab}"
export TF_VAR_aws_region="${TF_VAR_aws_region:-ap-southeast-2}"

# All messages go to stderr so functions can return values on stdout.
log()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*" >&2; }
ok()   { printf '    \033[32mOK\033[0m %s\n' "$*" >&2; }
info() { printf '    %s\n' "$*" >&2; }
die()  { printf '\n\033[1;31mSTOP: %s\033[0m\n' "$*" >&2; exit 1; }

confirm() {
  local ans
  printf '\n\033[1;33m%s\033[0m\nType yes to continue: ' "$*" >&2
  read -r ans <"${CONFIRM_TTY:-/dev/tty}"
  [ "$ans" = "yes" ] || die "not confirmed"
}

need() { for c in "$@"; do command -v "$c" >/dev/null || die "missing command: $c"; done; }

# A Kubernetes node's InternalIP. Use it in an assignment (ip="$(node_ip x)")
# so set -e stops the script when the node is not found.
node_ip() {
  local ip
  ip="$(kubectl get node "$1" -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}' 2>/dev/null)"
  [ -n "$ip" ] || die "no InternalIP for node $1 (kubectl get node $1)"
  echo "$ip"
}

# --- talosctl --------------------------------------------------------------

TC_FILE=""
setup_talosconfig() {
  umask 077
  TC_FILE="$(mktemp)"
  (cd "$TF_DIR" && terraform output -raw talosconfig) > "$TC_FILE"
  chmod 600 "$TC_FILE"
  export TALOSCONFIG="$TC_FILE"
  if [ -z "$TALOS_EP" ]; then
    TALOS_EP="$(node_ip "$TALOS_EP_NODE")"
  fi
  ok "Talos endpoint: $TALOS_EP_NODE"
  trap 'rm -f "$TC_FILE"; [ -n "${PF_PID:-}" ] && kill "$PF_PID" 2>/dev/null || true' EXIT
}

tctl() { talosctl -e "$TALOS_EP" "$@"; }

# Members as "name<TAB>id" from Kubernetes etcd.
k8s_etcd_members() {
  tctl -n "$TALOS_EP" etcd members 2>/dev/null | awk 'NR>1 {print $3"\t"$2}'
}

# Returns 0 when Kubernetes etcd has $1 members and every member answers.
etcd_ok() { # expected count
  local want="$1" n nodes out
  n="$(k8s_etcd_members | wc -l | tr -d ' ')"
  [ "$n" = "$want" ] || { ETCD_WHY="$n members, expected $want"; return 1; }
  nodes="$(tctl -n "$TALOS_EP" etcd members 2>/dev/null \
    | awk 'NR>1 {split($4,a,"//"); split(a[2],b,":"); print b[1]}' | paste -sd, -)"
  out="$(tctl -n "$nodes" etcd status 2>&1)" || { ETCD_WHY="$out"; return 1; }
  if echo "$out" | grep -iE "rpc error|deadline|refused|unavailable" >/dev/null; then
    ETCD_WHY="$out"; return 1
  fi
  ETCD_STATUS="$out"
}

check_k8s_etcd() { # expected count
  etcd_ok "$1" || die "Kubernetes etcd: $ETCD_WHY"
  echo "$ETCD_STATUS" >&2
  ok "Kubernetes etcd: $1 members, all answering"
}

wait_k8s_etcd() { # expected count, timeout seconds
  local i=0
  until etcd_ok "$1"; do
    i=$((i+10)); [ "$i" -lt "${2:-600}" ] || die "Kubernetes etcd did not settle: $ETCD_WHY"
    sleep 10
  done
  check_k8s_etcd "$1"
}

etcd_snapshot() {
  local f
  f="$REPO_ROOT/k8s-etcd-$(date +%Y%m%d-%H%M%S).db"
  tctl -n "$TALOS_EP" etcd snapshot "$f" >/dev/null
  ok "Kubernetes etcd snapshot: $f"
}

wait_talos_up() { # ip: Talos API answers with the cluster's credentials
  local i=0
  until talosctl -e "$1" -n "$1" version >/dev/null 2>&1; do
    i=$((i+10)); [ "$i" -lt 900 ] || die "$1 Talos API did not come back"
    sleep 10
  done
  ok "$1 Talos API up"
}

wait_talos_maintenance() { # $1 ip
  local i=0
  until talosctl -n "$1" -e "$1" --insecure get disks >/dev/null 2>&1; do
    i=$((i+10)); [ "$i" -lt 900 ] || die "$1 did not come up in maintenance mode"
    sleep 10
  done
  ok "$1 is in maintenance mode"
}

# --- Kubernetes ------------------------------------------------------------

check_nodes_ready() {
  local bad
  bad="$(kubectl get nodes --no-headers | awk '$2 !~ /^Ready/ {print $1}')"
  [ -z "$bad" ] || die "nodes not Ready: $bad"
  ok "all nodes Ready"
}

wait_node_ready() { # $1 node
  local i=0
  until kubectl get node "$1" --no-headers 2>/dev/null | awk '{print $2}' | grep '^Ready' >/dev/null; do
    i=$((i+10)); [ "$i" -lt 900 ] || die "$1 did not become Ready"
    sleep 10
  done
  ok "$1 Ready"
}

# --- Proxmox (via ssh + pvesh) --------------------------------------------

pve() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$PVE_SSH" pvesh "$@"; }

check_pve() {
  if [ -z "$PVE_SSH" ]; then
    local url host
    url="$(sops --decrypt --extract '["proxmox_url"]' "$REPO_ROOT/config/secrets/$TF_VAR_account.enc.yaml" 2>/dev/null)" \
      || die "can't read proxmox_url from config/secrets/$TF_VAR_account.enc.yaml (sops). Set PVE_SSH=root@<proxmox host> instead."
    host="$(printf '%s' "$url" | sed -E 's#^[a-zA-Z]+://##; s#[:/].*$##')"
    [ -n "$host" ] || die "proxmox_url has no host. Set PVE_SSH=root@<proxmox host>."
    PVE_SSH="root@$host"
  fi
  pve get /version --output-format json >/dev/null 2>&1 \
    || die "ssh $PVE_SSH needs a key (no password prompt allowed here). Run: ssh-copy-id $PVE_SSH, then: ssh -o BatchMode=yes $PVE_SSH pvesh get /version"
  ok "Proxmox reachable via $PVE_SSH"
}

# pvesh can print warnings such as "user config - ignore invalid privilege
# 'VM.Monitor'"; keep only the JSON line.
vm_status() {
  pve get "/nodes/$1/qemu/$2/status/current" --output-format json 2>/dev/null \
    | grep '^{' | jq -r .status
}

wait_vm_stopped() { # host vmid
  local i=0
  until [ "$(vm_status "$1" "$2")" = "stopped" ]; do
    i=$((i+5)); [ "$i" -lt 300 ] || die "VM $2 on $1 did not stop"
    sleep 5
  done
  ok "VM $2 stopped"
}

vm_set() { local h="$1" id="$2"; shift 2; pve set "/nodes/$h/qemu/$id/config" "$@" >/dev/null; }
vm_start() { pve create "/nodes/$1/qemu/$2/status/start" >/dev/null; ok "VM $2 started"; }

# Shut a running Talos node down cleanly and wait for Proxmox to see it off.
talos_poweroff() { # ip host vmid
  tctl -n "$1" shutdown --wait=false >/dev/null 2>&1 || true
  wait_vm_stopped "$2" "$3"
}

# --- Mayastor --------------------------------------------------------------

PF_PID=""
MS_API="http://127.0.0.1:18081/v0"
mayastor_api() {
  if [ -z "$PF_PID" ] || ! kill -0 "$PF_PID" 2>/dev/null; then
    kubectl -n openebs port-forward svc/openebs-api-rest 18081:8081 >/dev/null 2>&1 &
    PF_PID=$!
    sleep 3
  fi
}

volumes_json() { mayastor_api; curl -sf "$MS_API/volumes?max_entries=500"; }

# Every volume must keep at least one healthy, Online replica on a node other
# than $1, so taking $1 down loses no volume's last good copy. Waits for
# rebuilds up to 30 minutes.
wait_volumes_safe_without() { # node
  local node="$1" i=0 unsafe
  while :; do
    unsafe="$(volumes_json | jq -r --arg n "$node" '
      .entries[] | select(
        ([.state.replica_topology // {} | to_entries[] | .value
          | select(.node != $n and .state == "Online" and ((.["child-status"] // "Online") == "Online"))] | length) < 1
      ) | .spec.uuid')"
    [ -z "$unsafe" ] && { ok "every volume has a healthy copy off $node"; return; }
    i=$((i+30))
    if [ "$i" -ge 1800 ]; then
      info "these volumes have no healthy copy off $node:"; info "$unsafe"
      confirm "Go on anyway? Their data is lost (you said Mayastor data is disposable)."
      return
    fi
    info "waiting for rebuilds: $(echo "$unsafe" | wc -l | tr -d ' ') volume(s) only healthy on $node"
    sleep 30
  done
}

# Before a node goes down: wait until every volume is fully rebuilt (Online),
# so taking the node down costs redundancy, not a volume's second-last copy.
# Rebuilds here run at a few MB/s, so the default wait is long
# (VOLUME_WAIT_HOURS, default 8). Progress is printed every 5 minutes. If it
# runs out, it lists what is still rebuilding and asks before going on with
# only the "one healthy copy elsewhere" guarantee.
wait_volumes_rebuilt_before() { # node
  local node="$1" limit i=0 bad
  limit=$(( ${VOLUME_WAIT_HOURS:-8} * 3600 ))
  log "Waiting for all volumes to be fully rebuilt before $node goes down"
  while :; do
    bad="$(volumes_json | jq -r '.entries[] | select(.state.status != "Online")
      | .spec.uuid[0:8] + " " + .state.status + " "
        + ([.state.replica_topology // {} | to_entries[] | .value
            | select((.["rebuild-progress"] // null) != null)
            | "\(.node) \(.["rebuild-progress"])%"] | join(", "))')"
    [ -z "$bad" ] && { ok "all volumes Online (fully rebuilt)"; return 0; }
    if [ $((i % 300)) -eq 0 ]; then
      info "$(date +%H:%M) still rebuilding:"
      printf '%s\n' "$bad" | sed 's/^/      /' >&2
    fi
    i=$((i+30))
    if [ "$i" -ge "$limit" ]; then
      confirm "Volumes above are still not fully rebuilt after ${VOLUME_WAIT_HOURS:-8}h. Take $node down anyway? Those volumes then run on one fewer copy until they rebuild (a volume with no healthy copy elsewhere still blocks below)."
      return 0
    fi
    sleep 30
  done
}

# Can the other pools hold the copies that live on $1's pool? Each volume
# that loses a copy on $1 needs a new one on a pool that doesn't have one yet.
check_pool_room_without() { # node
  local node="$1" pools short
  mayastor_api
  pools="$(curl -sf "$MS_API/pools")"
  short="$(volumes_json | jq -r --arg n "$node" --argjson pools "$pools" '
    [$pools[] | select(.state.node != $n) | {id: .id, free: (.state.capacity - .state.used)}] as $p
    | [.entries[] | select([.state.replica_topology // {} | to_entries[] | .value.node] | index($n))] as $vols
    | $p[] | . as $pool
    | ([$vols[] | select([.state.replica_topology // {} | to_entries[] | .value.pool] | index($pool.id) | not)
        | select(.spec.num_replicas > ([.state.replica_topology // {} | to_entries[] | select(.value.node != $n)] | length))
        | .spec.size] | add // 0) as $need
    | select($need > $pool.free)
    | "\($pool.id): needs \($need/1073741824|floor) GiB, has \($pool.free/1073741824|floor) GiB free"')"
  if [ -n "$short" ]; then
    info "$short"
    confirm "Not every volume can get its copies back without $node (above); some stay Degraded. Go on anyway?"
  else
    ok "the other pools have room for the copies on $node"
  fi
}

wait_volumes_online() { # optional timeout
  local t="${1:-1800}" i=0 bad
  while :; do
    bad="$(volumes_json | jq -r '.entries[] | select(.state.status != "Online") | "\(.spec.uuid) \(.state.status)"')"
    [ -z "$bad" ] && { ok "all volumes Online"; return; }
    i=$((i+30)); [ "$i" -lt "$t" ] || { info "$bad"; return 1; }
    info "$(echo "$bad" | wc -l | tr -d ' ') volume(s) not Online yet"
    sleep 30
  done
}

wait_pool_online() { # node
  local i=0
  until kubectl -n openebs get diskpool "pool-on-$1" -o jsonpath='{.status.cr_state}{" "}{.status.pool_status}' 2>/dev/null | grep 'Online' >/dev/null; do
    i=$((i+10)); [ "$i" -lt 600 ] || die "pool-on-$1 not Online"
    sleep 10
  done
  ok "pool-on-$1 Online"
}

# --- Mayastor's own etcd (openebs-etcd-N on node-local storage) ------------

openebs_etcd_pod_on() { # node -> pod name or empty
  kubectl -n openebs get pods -l app.kubernetes.io/name=etcd -o json \
    | jq -r --arg n "$1" '.items[] | select(.spec.nodeName == $n) | .metadata.name' | head -1
}

ms_etcdctl() { # runs etcdctl in a member that is not on node $1
  local avoid="$1"; shift
  local pod
  pod="$(kubectl -n openebs get pods -l app.kubernetes.io/name=etcd -o json \
    | jq -r --arg n "$avoid" '[.items[] | select(.spec.nodeName != $n and .status.containerStatuses[0].ready == true)][0].metadata.name')"
  [ -n "$pod" ] && [ "$pod" != "null" ] || die "no Ready Mayastor etcd member${avoid:+ off $avoid}"
  kubectl -n openebs exec "$pod" -c etcd -- etcdctl "$@"
}

# "id, status, name, peer, client, learner" table; ids stay hex (jq would round them).
ms_etcd_started() { ms_etcdctl "$1" member list | awk -F', ' '$2 == "started" && $3 != ""' | wc -l | tr -d ' '; }

# Why the order below matters (Bitnami etcd setup script): a pod that starts
# on an EMPTY data dir joins the running cluster only if
# `etcdctl endpoint status --cluster` succeeds. Any registered member that
# isn't running (for example its own earlier registration) makes that fail,
# and the script then bootstraps a one-node cluster whose member ID its peers
# reject ("mismatch member"). So: the member is removed only while its pod
# cannot run, and the pod starts on an empty volume only once no member for
# it is registered and the cluster check passes.

ms_member_id_for() { # pod -> hex member id(s) registered with its peer URL
  ms_etcdctl "" member list | awk -F', ' -v p="$1." 'index($4, p) {print $1}'
}

ms_cluster_ok() { ms_etcdctl "" endpoint status --cluster >/dev/null 2>&1; }

ms_etcd_snapshot() {
  local f pod
  f="$REPO_ROOT/mayastor-etcd-$(date +%Y%m%d-%H%M%S).db"
  pod="$(kubectl -n openebs get pods -l app.kubernetes.io/name=etcd -o json \
    | jq -r '[.items[] | select(.status.containerStatuses[0].ready == true)][0].metadata.name')"
  kubectl -n openebs exec "$pod" -c etcd -- sh -c 'etcdctl snapshot save /tmp/ms.db >/dev/null && cat /tmp/ms.db' > "$f"
  [ -s "$f" ] || die "Mayastor etcd snapshot is empty"
  ok "Mayastor etcd snapshot: $f"
}

# Call after $1 is drained: its etcd pod is then Pending (its volume is pinned
# to the cordoned node), so removing the member can't trigger a re-register.
openebs_etcd_remove_member_on() { # node pod
  local node="$1" pod="$2" id
  [ -n "$pod" ] || { ok "no Mayastor etcd member on $node"; return 0; }
  if kubectl -n openebs get pod "$pod" -o jsonpath='{.spec.nodeName}{" "}{.status.phase}' 2>/dev/null \
      | grep "^$node Running" >/dev/null; then
    die "$pod still runs on $node; drain $node first"
  fi
  id="$(ms_member_id_for "$pod")"
  [ -n "$id" ] || { ok "$pod is not a member"; return 0; }
  ms_etcd_snapshot
  confirm "Remove Mayastor etcd member $pod (id ${id//$'\n'/ }) on $node? Its data is wiped with the node."
  for i in $id; do ms_etcdctl "" member remove "$i" >/dev/null; done
  ok "removed Mayastor etcd member $pod"
}

# Give $pod an empty volume on $node and let it join as a new member.
openebs_etcd_recreate_on() { # node pod
  local node="$1" pod="$2" i=0 id
  [ -n "$pod" ] || return 0
  log "Recreate Mayastor etcd member $pod on $node"
  kubectl cordon -l kubernetes.io/os=linux >/dev/null
  kubectl -n openebs delete pvc "data-$pod" --wait=false >/dev/null 2>&1 || true
  kubectl -n openebs delete pod "$pod" >/dev/null 2>&1 || true
  while kubectl -n openebs get pvc "data-$pod" -o jsonpath='{.metadata.deletionTimestamp}' 2>/dev/null | grep . >/dev/null; do
    sleep 5
  done
  id="$(ms_member_id_for "$pod")"
  if [ -n "$id" ]; then
    confirm "A stale registration for $pod exists (id ${id//$'\n'/ }). Remove it?"
    for i in $id; do ms_etcdctl "" member remove "$i" >/dev/null; done
  fi
  ms_cluster_ok || { kubectl uncordon "$node" >/dev/null; die "Mayastor etcd cluster check fails; not starting $pod (other nodes left cordoned)"; }
  ok "no member registered for $pod and the cluster check passes"
  kubectl -n openebs delete pod "$pod" --wait=false >/dev/null 2>&1 || true
  kubectl uncordon "$node" >/dev/null
  i=0
  sleep 15
  until kubectl -n openebs get pod "$pod" -o jsonpath='{.spec.nodeName}{" "}{.status.containerStatuses[0].ready}' 2>/dev/null | grep "^$node true" >/dev/null; do
    i=$((i+10))
    [ "$i" -lt 420 ] || die "$pod not Ready on $node (nodes still cordoned). Check: kubectl -n openebs exec $pod -c etcd -- sh -c 'tail -5 /tmp/tmp.*'"
    sleep 10
  done
  kubectl uncordon -l kubernetes.io/os=linux >/dev/null
  [ "$(ms_etcd_started "")" = "3" ] || die "Mayastor etcd does not show 3 started members"
  ms_cluster_ok || die "Mayastor etcd cluster check fails after the rejoin"
  ok "$pod rejoined on $node"
}

# --- Terraform -------------------------------------------------------------

tf() { (cd "$TF_DIR" && terraform "$@"); }

# Record moved.tf in the state with explicit `terraform state mv`, once.
# Targeted plans refuse to run while any moved block is still pending
# ("Moved resource instances excluded by targeting"), and a full plan can't be
# used yet because it would also try to destroy the retired VMs. Idempotent:
# a pair is skipped when its source is no longer in the state.
tf_record_moves() {
  local pairs from to n=0 state backup
  pairs="$(awk '
    /^[[:space:]]*from[[:space:]]*=/ {sub(/^[[:space:]]*from[[:space:]]*=[[:space:]]*/, ""); f=$0}
    /^[[:space:]]*to[[:space:]]*=/   {sub(/^[[:space:]]*to[[:space:]]*=[[:space:]]*/, ""); print f "\t" $0}
  ' "$TF_DIR/moved.tf")"
  state="$(tf state list)"
  while IFS="$(printf '\t')" read -r from to; do
    [ -n "$from" ] || continue
    if printf '%s\n' "$state" | grep -xF "$from" >/dev/null; then
      n=$((n+1))
    elif ! printf '%s\n' "$state" | grep -xF "$to" >/dev/null; then
      die "moved.tf: neither $from nor $to is in the Terraform state"
    fi
  done <<EOF_PAIRS
$pairs
EOF_PAIRS
  # Config-apply records of retired nodes. Targeted plans pull in
  # talos_machine_bootstrap, which depends on every controller apply, so these
  # orphans would show up as "destroy" in every plan. Forgetting them changes
  # nothing on the nodes.
  local a retired=""
  for a in "${RETIRED_APPLY[@]}"; do
    printf '%s\n' "$state" | grep -xF "$a" >/dev/null && retired="$retired $a"
  done
  [ "$n" -gt 0 ] || [ -n "$retired" ] || { ok "Terraform state already uses the new addresses"; return 0; }
  backup="$REPO_ROOT/terraform-state-before-moves-$(date +%Y%m%d-%H%M%S).tfstate"
  tf state pull > "$backup"
  [ -s "$backup" ] || die "could not back up the Terraform state"
  ok "Terraform state backup: $backup"
  info "moves to record:"
  printf '%s\n' "$pairs" | while IFS="$(printf '\t')" read -r from to; do
    printf '%s\n' "$state" | grep -xF "$from" >/dev/null && info "  $from -> $to"
  done
  for a in $retired; do info "  forget $a"; done
  confirm "Record these $n moves and forget the retired nodes' config-apply records in the Terraform state? (state only; nothing changes on the cluster)"
  while IFS="$(printf '\t')" read -r from to; do
    [ -n "$from" ] || continue
    printf '%s\n' "$state" | grep -xF "$from" >/dev/null || continue
    tf state mv -lock=true "$from" "$to" >/dev/null
    ok "moved $from -> $to"
  done <<EOF_PAIRS
$pairs
EOF_PAIRS
  for a in $retired; do tf state rm -lock=true "$a" >/dev/null && ok "forgot $a"; done
}

tf_apply_targets() { # targets...
  local args=() t
  for t in "$@"; do args+=("-target=$t"); done
  tf plan -input=false -out=/tmp/consolidate.tfplan ${args[@]+"${args[@]}"}
  local bad
  bad="$(tf show -no-color /tmp/consolidate.tfplan \
    | grep -E '^ *# .* (will be destroyed|must be replaced)' \
    | grep -v 'talos_cluster_kubeconfig.this must be replaced' || true)"
  if tf show -no-color /tmp/consolidate.tfplan | grep -E '^ *# .*proxmox_vm_qemu.* will be created' >/dev/null; then
    bad="$bad (creates a VM)"
  fi
  # A node's config may only change when that node is the target: a stray
  # update would push control plane config to a running worker.
  local t line
  while read -r line; do
    [ -n "$line" ] || continue
    for t in "$@"; do [ "$line" = "$t" ] && continue 2; done
    bad="$bad $line (config change on a node that isn't the target)"
  done <<EOF_CHANGED
$(tf show -no-color /tmp/consolidate.tfplan | sed -nE 's/^ *# (talos_machine_configuration_apply\.[^ ]+) will be .*/\1/p')
EOF_CHANGED
  [ -z "$bad" ] || { info "$bad"; die "plan would change something it must not (above); nothing applied"; }
  confirm "Apply the plan above?"
  tf apply -input=false /tmp/consolidate.tfplan
  rm -f /tmp/consolidate.tfplan
}

tf_state_rm_if_present() { # addresses...
  local a
  for a in "$@"; do
    if tf state list 2>/dev/null | grep -xF "$a" >/dev/null; then
      tf state rm "$a" >/dev/null && ok "removed from Terraform state: $a"
    else
      die "not in Terraform state: $a (check terraform state list; nothing was removed)"
    fi
  done
}

# --- Composite steps -------------------------------------------------------

drain() { # node
  if kubectl drain "$1" --ignore-daemonsets --delete-emptydir-data --timeout=10m >&2; then
    ok "$1 drained"; return
  fi
  confirm "Drain of $1 is blocked (usually a PodDisruptionBudget). Delete its remaining pods without eviction?"
  kubectl drain "$1" --ignore-daemonsets --delete-emptydir-data --disable-eviction --timeout=10m >&2
  ok "$1 drained"
}

# Retire a plain worker: no etcd, just drain and power off.
retire_worker() { # node ip host vmid tf_vm_addr
  local node="$1" ip="$2" host="$3" vmid="$4"
  log "Retire $node ($ip, VM $vmid on $host)"
  check_pool_room_without "$node"
  wait_volumes_rebuilt_before "$node"
  wait_volumes_safe_without "$node"
  confirm "Drain and power off $node? Its Mayastor pool goes away with it."
  drain "$node"
  talos_poweroff "$ip" "$host" "$vmid"
  kubectl delete node "$node" --wait=false >&2 || true
  tf_state_rm_if_present "$5"
  ok "$node retired (VM $vmid left stopped; delete it in Proxmox later)"
}

preflight() { # expected k8s etcd members
  need kubectl talosctl terraform jq ssh curl
  kubectl get --raw /readyz --request-timeout=15s >/dev/null 2>&1 \
    || die "kubectl can't reach the cluster from $(pwd). Run the script from the folder where kubectl works (e.g. cd proxmox-talos && ../scripts/consolidate/<script>)"
  ok "kubectl reaches the cluster"
  check_pve
  setup_talosconfig
  check_nodes_ready
  check_k8s_etcd "$1"
  tf_record_moves
  mayastor_api
  wait_volumes_online 60 || info "some volumes are not Online (shown above); the per-node gates still protect last copies"
  etcd_snapshot
}

# Promote a worker VM to control plane in place (pool disk kept).
promote() { # node ip host vmid cpu_args...
  local node="$1" ip="$2" host="$3" vmid="$4"; shift 4
  local members pod
  members="$(k8s_etcd_members | wc -l | tr -d ' ')"
  log "Promote $node ($ip, VM $vmid on $host)"
  pod="$(openebs_etcd_pod_on "$node")"
  [ -z "$pod" ] || [ "$(ms_etcd_started "$node")" = "3" ] || die "Mayastor etcd does not have 3 started members"
  wait_volumes_rebuilt_before "$node"
  wait_volumes_safe_without "$node"
  drain "$node"
  openebs_etcd_remove_member_on "$node" "$pod"
  confirm "Wipe $node's STATE and EPHEMERAL partitions now? (Only sda system partitions; the pool disk sdb is not touched.)"
  tctl -n "$ip" reset --system-labels-to-wipe STATE --system-labels-to-wipe EPHEMERAL --graceful=false --reboot=false --wait=false >/dev/null 2>&1 || true
  wait_vm_stopped "$host" "$vmid"
  vm_set "$host" "$vmid" "$@"
  ok "VM $vmid CPU set: $*"
  vm_start "$host" "$vmid"
  wait_talos_maintenance "$ip"
  tf_apply_targets "talos_machine_configuration_apply.controller[\"$node\"]"
  wait_k8s_etcd $((members+1)) 900
  wait_node_ready "$node"
  kubectl uncordon "$node" >/dev/null
  ok "$node uncordoned"
  wait_pool_online "$node"
  openebs_etcd_recreate_on "$node" "$pod"
}

# Retire an old control plane node (leaves etcd cleanly, powers off).
retire_master() { # node ip host vmid tf_vm_addr
  local node="$1" ip="$2" host="$3" vmid="$4" vm_addr="$5" members
  members="$(k8s_etcd_members | wc -l | tr -d ' ')"
  log "Retire $node ($ip, VM $vmid on $host)"
  check_k8s_etcd "$members"
  [ "$members" -ge 4 ] || die "only $members etcd members; promote first"
  confirm "Reset $node (leaves etcd, drains, powers off)? Kubernetes etcd goes $members -> $((members-1))."
  tctl -n "$ip" reset --graceful --reboot=false --wait=false >/dev/null 2>&1 || true
  wait_vm_stopped "$host" "$vmid"
  wait_k8s_etcd $((members-1)) 600
  kubectl delete node "$node" --wait=false >/dev/null 2>&1 || true
  tf_state_rm_if_present "$vm_addr"
  ok "$node retired (VM $vmid left stopped; delete it in Proxmox later)"
}

# Final memory needs the old VMs off first. One restart.
resize_memory() { # node ip host vmid mem_mib
  log "Give $1 its final memory (${5} MiB)"
  wait_volumes_rebuilt_before "$1"
  wait_volumes_safe_without "$1"
  talos_poweroff "$2" "$3" "$4"
  vm_set "$3" "$4" --memory "$5"
  vm_start "$3" "$4"
  wait_talos_up "$2"
  sleep 45  # let the node controller see the fresh kubelet, not the stale Ready
  wait_node_ready "$1"
  wait_pool_online "$1"
}
