#!/usr/bin/env bash
# `make apply` for proxmox-talos (docs/talos-terraform.md).
#
# Plans, looks at what talos_machine would do to each node, and only then
# applies that exact plan. It stops when:
#   - a talos_machine would be destroyed or replaced,
#   - more than one node would reboot in one apply (an OS upgrade, or a
#     machine config change that Talos' dry run says needs a reboot),
#   - a node would reboot while any node is not Ready, etcd does not
#     have all members answering, or any Mayastor volume is not Online.
# After an upgrade it waits for the node, etcd and every volume to be back.
#
# Plans without talos_machine changes apply like a plain `terraform apply`.
# TALOS_NODE=<hostname> plans and applies only that node (OS upgrades).
# Run from proxmox-talos via make (it needs `make prep` first).
set -euo pipefail

# shellcheck source=../consolidate/lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../consolidate/lib.sh"
need terraform jq

ACCOUNT="${TF_VAR_account}"
VARS="vars/$ACCOUNT.tfvars"
BACKUP_DIR="${BACKUP_DIR:-$HOME/homelab-backups}"
cd "$TF_DIR"

umask 077
WORK="$(mktemp -d)"
PLAN="$WORK/tfplan"
cleanup() { rm -rf "$WORK"; [ -n "${TC_FILE:-}" ] && rm -f "$TC_FILE"; [ -n "${PF_PID:-}" ] && kill "$PF_PID" 2>/dev/null || true; }
trap cleanup EXIT

# TALOS_NODE=<hostname> limits the apply to that node's talos_machine (and
# what it needs): the way to roll an OS upgrade through the nodes one by one.
TARGET=()
if [ -n "${TALOS_NODE:-}" ]; then
  TARGET=("-target=talos_machine.controller[\"$TALOS_NODE\"]")
fi

tf_plan() {
  terraform plan -lock=true -input=false -refresh=true -var-file="$VARS" -out="$PLAN" ${TARGET[@]+"${TARGET[@]}"}
  terraform show -json "$PLAN" > "$WORK/plan.json"
}

# talos_machine changes, one per line, fields split by "|" (tabs would merge
# empty fields in read): key, actions, node address, before image, after
# image, image unknown, config changes (true/false). Addresses stay in this
# script.
machine_changes() {
  jq -r '.resource_changes[]? | select(.type == "talos_machine")
    | select(.change.actions != ["no-op"] and .change.actions != ["read"])
    | [ .index, (.change.actions | join(",")),
        (.change.after.node // .change.before.node // ""),
        (.change.before.image // ""), (.change.after.image // ""),
        ((.change.after_unknown.image // false) | tostring),
        ((.change.after_unknown.machine_configuration_hash // false) | tostring) ] | join("|")' "$WORK/plan.json"
}

log "Planning"
tf_plan

# Image Factory schematics come first: until they exist, a node's image is
# unknown and nothing can tell whether applying would upgrade it.
if [ -n "$(machine_changes | awk -F'|' '$6 == "true"')" ]; then
  log "New Image Factory schematics are needed before talos_machine can be checked"
  info "This only registers the extension lists with factory.talos.dev. No node is touched."
  confirm "Create the schematics now (terraform apply -target=talos_image_factory_schematic.node)?"
  terraform apply -lock=true -input=false -auto-approve -var-file="$VARS" \
    -target=talos_image_factory_schematic.node
  log "Planning again"
  tf_plan
  [ -z "$(machine_changes | awk -F'|' '$6 == "true"')" ] \
    || die "a talos_machine image is still unknown after creating the schematics"
fi

CHANGES="$(machine_changes)"
NODE=""   # the one node this apply reboots, if any (bash 3.2: no empty arrays)

if [ -n "$CHANGES" ]; then
  echo "$CHANGES" | awk -F'|' '$2 ~ /delete/ {found=1; print "    " $1 ": " $2} END {exit !found}' >&2 \
    && die "the plan destroys or replaces a talos_machine (above). That never happens through make apply."

  need kubectl talosctl curl
  setup_talosconfig
  trap cleanup EXIT

  UPGRADES=""
  log "What talos_machine will do"
  while IFS='|' read -r -u 3 node actions addr before after _ cfg_changes; do
    want_tag="${after##*:}"
    want_schem=""
    case "$after" in factory.talos.dev/installer/*) want_schem="$(basename "${after%:*}")" ;; esac
    run_tag="$(kubectl get node "$node" -o jsonpath='{.status.nodeInfo.osImage}' | sed -nE 's/.*\((v[^)]*)\).*/\1/p')"
    [ -n "$run_tag" ] || die "can't read the running Talos version of $node (kubectl get node $node)"
    run_schem="$(talosctl -e "$addr" -n "$addr" get extensions -o json 2>/dev/null \
      | jq -r 'select(.spec.metadata.name == "schematic") | .spec.metadata.version' | head -1)"

    if [ "$actions" = "create" ]; then
      # Provider rule on create: upgrade when the running version differs, or
      # (factory images) when the running schematic differs.
      if [ "$run_tag" != "$want_tag" ] || { [ -n "$want_schem" ] && [ "$run_schem" != "$want_schem" ]; }; then
        info "$node: create, UPGRADES (running $run_tag, schematic ${run_schem:0:12}; wants $want_tag, ${want_schem:0:12})"
        UPGRADES="$UPGRADES $node"
      else
        ok "$node: create, takes over the node as it runs ($run_tag, schematic ${run_schem:0:12}); no restart"
      fi
    else
      # Provider rule on update: any change of image upgrades.
      if [ "$before" != "$after" ]; then
        info "$node: UPGRADE ${before##*/} -> ${after##*/}"
        UPGRADES="$UPGRADES $node"
      else
        ok "$node: no image change"
      fi
    fi

    # The machine config talos_machine sends (on create always, on update
    # when it changed): Talos' dry run says whether it would reboot the node.
    if [ "$actions" = "create" ] || [ "$cfg_changes" = "true" ]; then
      cfg="$WORK/$node.yaml"
      jq -r --arg n "$node" '.resource_changes[] | select(.type == "talos_machine" and .index == $n)
        | .change.after.machine_configuration // empty' "$WORK/plan.json" > "$cfg"
      [ -s "$cfg" ] || die "$node: the planned machine config is not known yet, so it can't be checked"
      dry="$(talosctl -e "$addr" -n "$addr" apply-config --dry-run --mode=auto --file "$cfg" 2>&1)" \
        || die "$node: talosctl apply-config --dry-run failed: $dry"
      if echo "$dry" | grep -q 'No changes'; then
        ok "$node: machine config unchanged"
      else
        mkdir -p "$BACKUP_DIR"
        echo "$dry" > "$BACKUP_DIR/config-diff-$node-$(date +%Y%m%d-%H%M%S).txt"
        info "$node: machine config changes; full diff in $BACKUP_DIR (may hold secrets, don't paste it)"
        if echo "$dry" | grep -q 'with a reboot'; then
          info "$node: this config change REBOOTS the node"
          case " $UPGRADES " in *" $node "*) ;; *) UPGRADES="$UPGRADES $node" ;; esac
        else
          ok "$node: Talos applies it without a reboot"
        fi
      fi
    fi
  done 3<<< "$CHANGES"

  set -- $UPGRADES
  [ "$#" -le 1 ] \
    || die "this plan restarts $# nodes ($*). Change one node per apply: only one node may be down at a time."
  NODE="${1:-}"

  mkdir -p "$BACKUP_DIR"
  STAMP="$(date +%Y%m%d-%H%M%S)"
  terraform state pull > "$BACKUP_DIR/tfstate-$ACCOUNT-$STAMP.json"
  ok "Terraform state saved: $BACKUP_DIR/tfstate-$ACCOUNT-$STAMP.json (holds secrets; keep it out of the repo)"

  if [ -n "$NODE" ]; then
    MASTERS="$(terraform output -json master_nodes | jq length)"
    # talosctl talks to etcd through a node that stays up.
    TALOS_EP_NODE="$(terraform output -json master_nodes | jq -r --arg n "$NODE" '[.[] | select(.hostname != $n)][0].hostname')"
    TALOS_EP="$(node_ip "$TALOS_EP_NODE")"
    log "Pre-flight before $NODE reboots (etcd via $TALOS_EP_NODE)"
    check_nodes_ready
    check_k8s_etcd "$MASTERS"
    wait_volumes_online 60 || die "not every Mayastor volume is Online (above). Wait for rebuilds, then run make apply again."
    tctl -n "$TALOS_EP" etcd snapshot "$BACKUP_DIR/k8s-etcd-$STAMP.db" >/dev/null
    ok "etcd snapshot: $BACKUP_DIR/k8s-etcd-$STAMP.db"
    confirm "Apply? $NODE reboots (about 5-10 minutes)."
  else
    confirm "Apply? talos_machine reboots no node."
  fi
else
  confirm "Apply the plan above?"
fi

terraform apply -lock=true -input=false -parallelism=1 "$PLAN"

if [ -n "$NODE" ]; then
  log "Waiting for $NODE, etcd and Mayastor"
  sleep 120   # let Kubernetes and Mayastor notice the reboot before checking
  wait_node_ready "$NODE"
  wait_k8s_etcd "$MASTERS" 900
  wait_volumes_online $(( ${VOLUME_WAIT_HOURS:-8} * 3600 )) \
    || die "volumes are still rebuilding (above). Don't upgrade another node until they are all Online."
  ok "$NODE is back and the cluster is whole again. The next node can go in its own apply."
fi
