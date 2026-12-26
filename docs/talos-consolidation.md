# Talos consolidation: one VM per Proxmox server

Goal: run a single Talos VM per Proxmox server that is both control plane and
storage/workload node. One worker per server is promoted to control plane
(keeping its hostname and Mayastor pool disk), then that server's old master
is retired.

| Server        | Kept node (becomes control plane) | Retired                          |
|---------------|-----------------------------------|----------------------------------|
| hp-z-server-b | talos-worker-06 (10.30.0.26)      | talos-master-02                  |
| hp-z-server-a | talos-worker-02 (10.30.0.22)      | talos-master-01                  |
| hp-gpu        | talos-worker-00 (10.30.0.20)      | talos-master-00, talos-worker-01 |

## How the config supports it

- A `master_nodes` entry in `config/vars/homelab.json` with `"storage": true`
  gets the Mayastor machine config (hugepages, `openebs.io/engine=mayastor`,
  `/var/openebs` and `/var/local` mounts), a DiskPool `pool-on-<hostname>` on
  `/dev/sdb`, and has `node.kubernetes.io/exclude-from-external-load-balancers`
  removed.
- Control plane nodes without `storage` get that label set explicitly. Cilium L2
  announcements and the Envoy dataplane skip any node with the label.
- The Proxmox VM modules ignore all changes (`ignore_changes = all`), so CPU,
  RAM and disk are changed by hand in Proxmox.

## Gate (before starting and before each server)

- All nodes Ready; `talosctl etcd status` healthy on every member.
- `kubectl mayastor get volumes`: all Online. `kubectl -n openebs get diskpools`: all Online.
- ArgoCD apps Synced/Healthy; fresh `talosctl etcd snapshot`.

## Promoting one server (example: worker-06 replaces master-02)

1. Snapshot worker-06's OS disk (`scsi0`) in Proxmox.
2. `kubectl drain talos-worker-06 --ignore-daemonsets --delete-emptydir-data`,
   `talosctl -n 10.30.0.26 shutdown`, detach `scsi1` in Proxmox (kept as
   `unused0`), boot.
3. `talosctl -n 10.30.0.26 reset --system-labels-to-wipe STATE --system-labels-to-wipe EPHEMERAL --reboot`
   (node comes back in maintenance mode).
4. Move worker-06's entry to `master_nodes` with `"storage": true` (PR), render
   its controlplane config from Terraform and
   `talosctl apply-config --insecure -n 10.30.0.26 --file <config>`.
   `talosctl etcd members` must show 4 healthy members.
   Moving the entry changes Proxmox module addresses and VM ids, so the PR that
   moves it must also map the existing VM (import/`moved`) before any full
   `terraform apply`, or Terraform will try to clone a new VM.
5. Shut down, reattach the disk as `scsi1`, boot. Pool must be Online and all
   volumes return to Online.
6. `talosctl -n 10.30.0.12 reset --graceful --reboot=false`,
   `kubectl delete node talos-master-02`, shut the VM down (delete later).
7. Give the freed CPU/RAM to worker-06, grow `scsi0`, reboot, run the gate.

hp-gpu: drain and retire talos-worker-01 first (shut down, wait for every
volume to be Online on the remaining pools, then remove it from
`worker_nodes`), then promote talos-worker-00.
