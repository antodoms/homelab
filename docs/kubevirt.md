# KubeVirt: VMs inside the cluster

`addons/kubevirt` and `addons/cdi` let the cluster run real VMs (QEMU/KVM)
next to its pods, so guests that used to live on Proxmox can move in. Both
are CNCF KubeVirt projects, Apache 2.0.

- **KubeVirt** (operator + `KubeVirt` CR): a VM is a `VirtualMachine`
  object; it runs inside a `virt-launcher` pod on one node.
- **CDI** (operator + `CDI` CR): fills a VM disk (a PVC) from an uploaded
  qcow2/raw image or a URL. A `DataVolume` is a PVC plus "fill it from X".

## Why this works on Talos-in-Proxmox

The Talos nodes are themselves Proxmox VMs. KubeVirt needs `/dev/kvm` inside
them, which takes nested virtualization:

- The Talos VMs use CPU type `host` (Terraform modules), so the `vmx` flag
  passes through.
- `cat /sys/module/kvm_intel/parameters/nested` is `Y` on all three Proxmox
  hosts (checked 2027-01-03). If a host ever says `N`: add
  `options kvm_intel nested=1` to `/etc/modprobe.d/kvm.conf`, reboot the
  host, and restart its Talos VM.

Check after the sync:

```sh
kubectl -n kubevirt get kubevirt kubevirt -o jsonpath='{.status.phase}'   # Deployed
kubectl get nodes -L kubevirt.io/schedulable                              # true on each node
kubectl get cdi cdi -o jsonpath='{.status.phase}'                         # Deployed
```

A node without `/dev/kvm` shows `kubevirt.io/schedulable=false`.

## Storage

- VM disks go on Mayastor like any PVC. Mayastor volumes are ReadWriteOnce,
  so there's **no live migration**: draining a node restarts its VMs on
  another node (a short outage), and the descheduler leaves them alone
  (`ignorePvcPods`).
- CDI converts qcow2 uploads in a temporary "scratch" PVC on
  `mayastor-sc-2repl`, deleted when the import is done. An import needs
  free pool space for the disk plus the scratch copy for a short while.

## Placement

virt-api, virt-controller and the CDI control pods stay off hp-gpu
(`homelab/critical-apps=avoid`, docs/critical-apps.md). `virt-handler` is a
DaemonSet on every node. Each VM sets its own placement.

## virtctl

The CLI for consoles, uploads and start/stop. On the Mac:

```sh
brew install virtctl          # or: kubectl krew install virt  (then `kubectl virt ...`)
virtctl version               # client should match the server (1.10)
```

Useful commands:

```sh
virtctl -n <ns> console <vm>          # serial console (Ctrl+] to leave)
virtctl -n <ns> vnc <vm>              # graphical console
virtctl -n <ns> start|stop|restart <vm>
```

## Network

A VM gets the pod network (masquerade): it reaches what a pod reaches, and
a `Service` in front of it makes it reachable inside the cluster. Cilium is
off, so NetworkPolicies are **not enforced**: a VM can reach the home
network just like a pod can. Keep that in mind for anything internet-facing.

## Upgrades

Bump the release in each `kustomization.yaml` one minor version at a time
(KubeVirt first, then CDI). The operators upgrade their own components;
running VMs pick up the new virt-launcher on their next restart.
