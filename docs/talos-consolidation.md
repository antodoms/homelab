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

Node-local data that the reset wipes (everything under `/var` is on EPHEMERAL):
Mayastor's own etcd (`openebs-etcd-*`, localpv hostpath) and MinIO
(`openebs-minio-*`, only used by the disabled OpenEBS Loki). Check
`kubectl -n openebs get pods -o wide | grep -E 'etcd|minio'` and handle any
member on the node as below. The Mayastor pool disk (`scsi1` = `/dev/sdb`) is
separate and is detached during the reset.

1. Snapshot worker-06's OS disk (`scsi0`) in Proxmox; `talosctl etcd snapshot`.
2. If `openebs-etcd-N` runs on the node: back it up and remove it from the
   Mayastor etcd cluster *before* the wipe, so a fresh member can join later
   without an ID clash:
   `kubectl -n openebs exec openebs-etcd-0 -- etcdctl snapshot save /tmp/s.db`,
   `kubectl -n openebs cp openebs-etcd-0:/tmp/s.db ./mayastor-etcd.db`,
   `kubectl -n openebs exec openebs-etcd-0 -- etcdctl member list -w table`,
   `kubectl -n openebs exec openebs-etcd-0 -- etcdctl member remove <id of openebs-etcd-N>`.
   (Use a pod that is not on the node.) The cluster runs on 2 members until the
   node is back.
3. `kubectl drain talos-worker-06 --ignore-daemonsets --delete-emptydir-data`.
   `openebs-etcd-N` goes Pending (its PV is pinned to the node); that's expected.
   `talosctl -n 10.30.0.26 shutdown`, detach `scsi1` in Proxmox (kept as
   `unused0`), boot.
4. `talosctl -n 10.30.0.26 reset --system-labels-to-wipe STATE --system-labels-to-wipe EPHEMERAL --reboot`
   (node comes back in maintenance mode).
5. Merge the PR that moves the node's entry to `master_nodes` (with `"storage": true`
   and its `vm_id`) and adds the `moved` blocks, then run `terraform plan`. The
   plan must show no Proxmox VM created or destroyed; if it does, stop. Then run
   `terraform apply`: it pushes the controlplane config to the node in
   maintenance mode, and the node joins etcd. `talosctl etcd members` must show
   4 healthy members.
6. Shut down, reattach the disk as `scsi1` (so it is `/dev/sdb` again), boot.
   Check: node Ready with `openebs.io/engine=mayastor` and no NoSchedule taint,
   `openebs-io-engine` pod Running on it, pool Online, all volumes Online.
7. Recreate the Mayastor etcd member's volume. Its PV is a `local` PV (the
   OpenEBS hostpath provisioner sets `spec.local.path` and only creates the
   directory when provisioning), so after the wipe the pod sits in
   ContainerCreating on a missing path. Pin the new volume to this node by
   temporarily cordoning the other nodes that don't hold a member (the old
   masters and any worker being retired; the hard anti-affinity already keeps it
   off the two nodes that do), then:
   `kubectl -n openebs delete pvc data-openebs-etcd-N --wait=false`,
   `kubectl -n openebs delete pod openebs-etcd-N`.
   Wait for the new PVC to bind on this node and the pod to run, then uncordon.
   The empty member should add itself to the cluster (`etcdctl member list`
   shows 3 started). If it crash-loops instead, run
   `etcdctl member add openebs-etcd-N --peer-urls=http://openebs-etcd-N.openebs-etcd-headless.openebs.svc.cluster.local:2380`
   from another member, then delete the pod once more.
8. `talosctl -n 10.30.0.12 reset --graceful --reboot=false`,
   `kubectl delete node talos-master-02`, shut the VM down (delete later).
9. Give the freed CPU/RAM to worker-06, grow `scsi0`, reboot, run the gate.

Final sizes (hosts are all Xeon E5-2682 v4):

| Server | Host | Final VM |
|---|---|---|
| hp-gpu | 64 threads (2 sockets), 188.7 GiB | 24 vCPU (2 sockets x 12, NUMA on), 144 GiB |
| hp-z-server-a | 32 threads, 94.2 GiB | 16 vCPU, 72 GiB |
| hp-z-server-b | 32 threads, 62.7 GiB | 16 vCPU, 48 GiB |

Resize only after the server's old VMs are shut down; the RAM isn't free before.

hp-gpu: drain and retire talos-worker-01 first (shut down, wait for every
volume to be Online on the remaining pools, then remove it from
`worker_nodes`), then promote talos-worker-00.
