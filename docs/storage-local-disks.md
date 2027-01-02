# Mayastor on local disks (off the NAS)

Mayastor's pools used to sit on `/dev/sdb` (scsi1), a 500G file on the
asustorNAS storage, so every app write went over the network to the NAS. This
moves each node's pool onto a new local disk (scsi2) on the server's own ZFS
pool `storage`. The NAS keeps media (NFS), backups and the cloud-init drives.

Nothing here stops a node. Volumes stay online the whole time.

| Server | VM | Node | `storage` (ZFS mirror) |
|---|---|---|---|
| hp-gpu | 300 | talos-worker-00 | 2x 900G SAS 10k |
| hp-z-server-a | 302 | talos-worker-02 | 2x 1TB SATA 7.2k |
| hp-z-server-b | 303 | talos-worker-06 | 2x 1TB SATA 7.2k (the dead Toshiba was replaced by a WD Blue, 2026-12-31) |

## How it works

- `addons/openebs-deps` creates `pool-local-<node>` on
  `/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi2` for every node in
  `openebs.localPoolNodes` (chart/values.yaml). The by-id name doesn't change
  when other disks come and go, unlike `sdX`. The pool is created with
  `maxExpansion: 5x`, so it can grow in place later (see "Bigger drives").
- `make storage-move NODE=<node>` cordons `pool-on-<node>` (no new copies go
  there) and then, one volume at a time:
  - 3-copy volumes: removes the copy on that node (Mayastor removes copies on
    a cordoned node first) and adds it back. Every other node already has a
    copy, so the new one can only go to that node's new local pool. The
    volume runs on 2 copies until the rebuild finishes; the script waits
    before the next volume.
  - 1 or 2-copy volumes (for example the critical apps' volumes on
    worker-02 and worker-06): add a spare copy on a node without one, remove
    the copy on that node, add it back on its new local pool (the other
    nodes are cordoned for that moment so it can only land there), then drop
    the spare. The copies end up on the same nodes as before and never fall
    below the volume's count.
  - Volumes no pod is using (no target) are skipped and listed, because a new
    copy is only rebuilt while the volume is in use. Start their app (or
    delete the volume) and run the same command again.
  It is safe to stop with Ctrl-C and rerun: it continues with what is left.
  If it stops mid-volume, check `kubectl mayastor get volumes`: a volume
  left with one copy more or fewer than its class can be set back with
  `kubectl mayastor scale volume <uuid> <n>`, and a node left cordoned with
  `kubectl mayastor uncordon node <node> storage-move`.
- `retireNasPools: true` (last PR) drops every `pool-on-<node>`. A pool that
  still holds a copy refuses to go, so this can't lose data.
- `make storage-retire-nas` then detaches scsi1 and deletes the 500G NAS files.

Run every `make` from `proxmox-talos` on the Mac, as for the consolidation.
Proxmox access goes through ssh to a Proxmox host (`PVE_SSH`, as for the
consolidation scripts).

## Steps

Status (2027-01-02): steps 1 to 4 are done; every volume is on the local
pools and the NAS pools are empty. Step 5 is the PR setting
`retireNasPools: true`: merge it only once no replica at all is left on any
`pool-on-*` pool (strays included), because Mayastor refuses to delete a pool
that still holds one and its DiskPool then hangs in Terminating.

1. **Attach the local disks** (hp-gpu and hp-z-server-a; live, no reboot):

   ```
   make storage-disks NODES="talos-worker-00 talos-worker-02"
   ```

   It refuses a server whose `storage` mirror isn't ONLINE. Disk size is
   `DISK_GB` (default 400).

2. **Merge the PR.** ArgoCD creates `pool-local-talos-worker-00` and
   `pool-local-talos-worker-02`. Check: `kubectl -n openebs get diskpool`
   shows both Online with ~400GiB. From now on new copies prefer them.

3. **Move hp-gpu, then hp-z-server-a:**

   ```
   make storage-move NODE=talos-worker-00
   make storage-move NODE=talos-worker-02
   ```

4. **Repair hp-z-server-b's mirror** (below), then attach its disk, add
   `talos-worker-06` to `localPoolNodes` (small PR), and move it:

   ```
   make storage-disks NODES=talos-worker-06
   make storage-move NODE=talos-worker-06
   ```

5. **Retire the NAS pools:** PR setting `openebs.retireNasPools: true`. Once
   `kubectl -n openebs get diskpool` shows only the `pool-local-*` pools:

   ```
   make storage-retire-nas
   ```

## hp-z-server-b: power off to fix the second disk

Done on 2026-12-31 (WD Blue WD10EZEX fitted). Kept for the next disk swap.
Note that hp-z-server-b now stops at power-on on a missing memory fan
message (517/520) until someone presses Enter, so it can't restart
unattended until the fan is fitted ([hardware.md](hardware.md)).

Do this after step 3 (so the copies it rebuilds from are local and fast) and
before hp-z-server-b's own move. Don't run it while a `storage-move` is
running. talos-worker-06 is one of three control plane and storage nodes: the
cluster keeps working on the other two while it is off, but nothing else may
be down at the same time.

1. Check everything is healthy: all nodes Ready, `kubectl mayastor get
   volumes` all Online, and 3 etcd members.
2. Move pods off and shut the VM down cleanly:

   ```
   kubectl drain talos-worker-06 --ignore-daemonsets --delete-emptydir-data --timeout=10m
   talosctl -n <talos-worker-06 address> shutdown
   ```

   (`kubectl get node talos-worker-06 -o wide` shows the address.) The Mayastor etcd pod
   on that node stays Pending; that's expected.
3. Shut the server down: Proxmox UI, hp-z-server-b, Shutdown. VM 303 is the
   only guest on it.
4. Reseat the cable of the missing disk, or fit the new drive. Power on.
   VM 303 starts by itself (onboot).
5. `kubectl uncordon talos-worker-06`, wait for Ready, and let volumes
   rebuild (Online again).
6. Fix the mirror in the hp-z-server-b shell:
   - If the old Toshiba is back: `zpool online storage 4853564772857504611`
     (or `zpool clear storage`), then watch `zpool status storage`.
   - With a new drive: find it with `ls -l /dev/disk/by-id/ | grep -v part`,
     then
     `zpool replace storage 4853564772857504611 /dev/disk/by-id/<new-disk>`.
   Resilvering copies only what's used (about 25 GB today), so it's quick.
   Done when `zpool status storage` shows ONLINE.

## Bigger drives later

The ZFS pool can be upgraded in place, so data moved onto `storage` now
doesn't need moving again:

1. `zpool set autoexpand=on storage`
2. Replace one disk of the mirror at a time (`zpool replace storage <old>
   <new>`), waiting for each resilver to finish. A mirror only grows once
   both disks are bigger.
   The Z440s have no spare bay, so swap one disk at a time: `zpool offline
   storage <old>`, power off the server (steps above), fit the new disk in its
   place, then `zpool replace storage <old> /dev/disk/by-id/<new>`. On
   hp-z-server-b the missing disk's slot is already free.
3. Grow the Mayastor disk: `qm resize <vmid> scsi2 +<size>G`, then expand the
   pool: `kubectl -n openebs annotate dsp pool-local-<node> openebs.io/expand=true`
   or the REST call `PUT /v0/pools/pool-local-<node>/expand`. `maxExpansion:
   5x` allows up to 2000G on a 400G pool.

Keep `storage` under ~75% full (ZFS slows down when nearly full).
