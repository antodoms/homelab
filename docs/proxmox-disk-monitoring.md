# Proxmox host disk & ZFS monitoring

The Proxmox hosts (hp-gpu, hp-z-server-a, hp-z-server-b) sit outside
Kubernetes, so the cluster's own node-exporter can't see their disks. Each host
runs two small exporters that the in-cluster Prometheus scrapes over the LAN:

| Exporter | Port | What it gives us |
|---|---|---|
| node_exporter 1.13.1 | 9100 | ZFS pool state (`node_zfs_zpool_state`), disk I/O, filesystems, uptime |
| smartctl_exporter 0.14.0 (0.15.0 breaks on SAS disks) | 9633 | Per-disk SMART: health, temperature, reallocated/pending sectors, NVMe wear and media errors, SAS grown defects |

Both are upstream Prometheus / prometheus-community binaries, pinned by
version and SHA-256, run by systemd.

Temperatures (CPU, GPU, memory, board), fans and power, including the
`ipmi_exporter` on hp-gpu: docs/server-temperatures.md.

What you get:

- **Grafana dashboard** "Proxmox hosts: disks & ZFS": pool state now and over
  time, a disk inventory with SMART columns, temperatures, disks-visible count,
  busy %, latency and filesystem use.
- **Alerts** (warning/critical go to Telegram):
  - `ProxmoxZpoolNotOnline`: a pool is DEGRADED/FAULTED/UNAVAIL (critical). This
    is the one that catches a mirror member going missing.
  - `ProxmoxDiskDisappeared`: a host sees fewer disks than at any time in the
    last 7 days (critical).
  - `ProxmoxDiskSmartFailed`, `ProxmoxNvmeUnhealthy` (critical);
    `ProxmoxDiskBadSectors`, `ProxmoxDiskGrownDefects`, `ProxmoxDiskWearHigh`,
    `ProxmoxDiskHot`, `ProxmoxRootFilesystemFull` (warning).
  - `ProxmoxExporterDown`: a host or exporter is unreachable, so its disks are
    unmonitored (warning).

Config lives in `addons/kube-prometheus-stack/values.yaml`
(`additionalScrapeConfigs`, `additionalPrometheusRulesMap`) and
`addons/kube-prometheus-stack/dashboards/proxmox-disks.json`.

## Install / upgrade the exporters (once per host)

As root on hp-gpu (it can SSH to the other two):

```bash
curl -fsSLO https://raw.githubusercontent.com/antodoms/homelab/main/scripts/proxmox-monitoring/install-exporters.sh
bash install-exporters.sh              # all three hosts
# or: bash install-exporters.sh hp-z-server-b
```

For each host it prints its addresses, the ZFS pools and their state, and how
many disks smartctl sees.

### Tell Prometheus where the hosts are (SOPS, once)

Host addresses are not in Git. Prometheus reads them from the encrypted
`config/secrets/homelab.enc.yaml`, key `kube-prometheus-stack.proxmoxHosts`
(host name -> address). Until it is set, no Proxmox targets exist and the
dashboard is empty.

```bash
sops config/secrets/homelab.enc.yaml
```

Under the existing top-level `kube-prometheus-stack:` key (next to `grafana:`
and `alertmanager:`), add, using the addresses the script printed:

```yaml
kube-prometheus-stack:
    proxmoxHosts:
        hp-gpu: <address of hp-gpu>
        hp-z-server-a: <address of hp-z-server-a>
        hp-z-server-b: <address of hp-z-server-b>
```

Save, check `git diff` shows only `ENC[...]` values, commit and push to
`main`. ArgoCD picks it up on its next sync. The host name becomes the `host`
label on every metric, dashboard row and alert; the address only lives inside
Prometheus (its `instance` label), not in the repo.

If the Proxmox firewall is enabled at datacenter or host level, allow TCP 9100
and 9633 from the cluster nodes. The exporters have no auth; they expose only
metrics (disk models/serials, usage), on the LAN.

To remove: `systemctl disable --now node_exporter smartctl_exporter` and delete
`/etc/systemd/system/{node,smartctl}_exporter.service` and the binaries in
`/usr/local/bin`.

## Checking it works

- Prometheus → Status → Targets: jobs `proxmox-node` and `proxmox-smartctl`,
  3 targets each, UP.
- Grafana → Dashboards → "Proxmox hosts: disks & ZFS".
- `ProxmoxZpoolNotOnline` fired for hp-z-server-b's DEGRADED mirror until its
  dead disk was replaced (2026-12-31); all pools should now be ONLINE and the
  alert quiet.

## When the pool alert fires

```bash
zpool status -x                  # which pool/disk
lsblk -d -o NAME,MODEL,SERIAL,SIZE
dmesg | grep -iE 'ata[0-9]|sas|nvme' | tail
```

A disk that is UNAVAIL and absent from `lsblk` has dropped off the bus (dead
disk, cable or power). Reseat or replace it, then
`zpool replace <pool> <old-id> /dev/disk/by-id/<new-disk>` and watch the
resilver in the dashboard.
