# Talos consolidation: one VM per Proxmox server

Status: finished (December 2026). Kept as a record; current node sizes are
in the README and `config/vars/homelab.json`.

Goal: run a single Talos VM per Proxmox server that is both control plane and
storage/workload node. One worker per server is promoted to control plane
(keeping its hostname and Mayastor pool disk), then that server's old master
is retired.

| Server        | Kept node (becomes control plane) | Retired                          |
|---------------|-----------------------------------|----------------------------------|
| hp-z-server-b | talos-worker-06                   | talos-master-02                  |
| hp-z-server-a | talos-worker-02                   | talos-master-01                  |
| hp-gpu        | talos-worker-00                   | talos-master-00, talos-worker-01 |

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

## Scripted path for the rest (scripts/consolidate)

worker-06 was promoted by hand (section below). The rest runs as one script per
server, on `main`, from a folder where `kubectl` works (e.g. `proxmox-talos`, as `../scripts/consolidate/...`), on a machine with `kubectl`, `talosctl`,
`terraform`, `jq`, `sops` and SSH as root to a Proxmox node (`PVE_SSH`, default
root@ the host in `proxmox_url` from the SOPS file; `pvesh` there reaches every
host). Node addresses come from `kubectl get node`, not from the repo:

```
scripts/consolidate/1-hp-z-server-b.sh   # kubeconfig -> worker-06, retire master-02, worker-06 to 48 GiB
scripts/consolidate/2-hp-z-server-a.sh   # promote worker-02 (16 cores), retire master-01, 72 GiB
scripts/consolidate/3-hp-gpu.sh          # retire worker-01, promote worker-00 (2x12 cores, NUMA), retire master-00, 144 GiB, drop pool-on-talos-worker-01, full plan
```

Or, from `proxmox-talos`: `make consolidate-1`, `make consolidate-2`,
`make consolidate-3` (same inputs as `make apply`).

Phase 1 first records `moved.tf` in the state with `terraform state mv` (after
`terraform state pull` to a backup file in the repo root) and forgets the
retired nodes' config-apply records. Targeted plans refuse to run while moves
are pending, and a full plan can't be used before the retired VMs are gone.
Every plan is checked: nothing may be destroyed or replaced (except the
kubeconfig), no VM created, and no node's config may change unless that node is
the target. The kubeconfig is moved to talos-worker-06 only in phase 3, because
its plan includes every node's config.

Each script stops on the first failed check and asks for a typed `yes` before
every wipe, every etcd member change and every `terraform apply` (after showing
the plan; it refuses a plan that creates, destroys or replaces a VM or the
bootstrap). It takes a Kubernetes etcd snapshot (and a Mayastor etcd snapshot
before removing a member) into the repo root; those files are untracked.

What a promotion does: drain; remove that node's Mayastor etcd member while its
pod can't run; reset STATE+EPHEMERAL without reboot (the VM powers off; the
pool disk `sdb` is not wiped, so it isn't detached); set final cores; start;
targeted apply of the control plane config; wait for the 4th etcd member and
Ready; uncordon; recreate the Mayastor etcd member on an empty volume.

Volume waits: before a storage node goes down the script first waits until every
volume is fully rebuilt (Online; `VOLUME_WAIT_HOURS`, default 8, progress every
5 minutes), then asks if that runs out. It also always waits until every
Mayastor volume has a healthy copy on another node. After 30 minutes it asks
whether to go on anyway (that volume's data would be lost).

Mayastor etcd rejoin: Bitnami's setup script joins the existing cluster from
an empty data dir only if `etcdctl endpoint status --cluster` succeeds. A
registered but not running member (such as the pod's own earlier
registration) makes it bootstrap a one-node cluster with a rejected member ID
("mismatch member"). The scripts therefore remove the member only while the
pod is Pending, and start it on a fresh PVC only after the cluster check
passes, with every other node cordoned for that minute.

Terraform: resources are keyed by hostname (`moved.tf`). Retired nodes are
removed from state by the scripts; until phase 3 finishes, a full
`terraform plan` stops on `prevent_destroy` for them, which is expected. Don't
run a full apply in between. Old VMs (200, 201, 202, 301) are left stopped;
delete them in Proxmox afterwards.

## Promoting one server (example: worker-06 replaces master-02)

Manual steps, as used for worker-06.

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
   `talosctl -n <worker-06 IP> shutdown`, detach `scsi1` in Proxmox (kept as
   `unused0`), boot.
4. `talosctl -n <worker-06 IP> reset --system-labels-to-wipe STATE --system-labels-to-wipe EPHEMERAL --reboot`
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
8. `talosctl -n <master-02 IP> reset --graceful --reboot=false`,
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
