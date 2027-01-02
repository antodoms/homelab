# Server temperatures, fans and power

Grafana dashboard **"Servers: temperatures"** shows, per Proxmox server:

| What | hp-gpu (ML350 Gen9) | hp-z-server-a / -b (Z440) | Source |
|---|---|---|---|
| CPU package + each core | yes (2 sockets) | yes | host `node_exporter`, hwmon `coretemp` |
| GPU | - | RX 470 (z-a) via talos-worker-02: temperature and power, no fan speed; z-b's Quadro 400 only if the host driver (nouveau) is loaded | cluster node-exporter / host hwmon |
| Memory (DIMMs) | yes, per DIMM group | only if the kernel finds DIMM sensors (`jc42`), usually not | iLO via `ipmi_exporter` / hwmon |
| Chipset, inlet air, VRs, PSUs, controllers | yes | board sensors via HP WMI (`hp` chip) | iLO / hwmon |
| Disks and NVMe | yes | yes | `smartctl_exporter`, hwmon `nvme` |
| Fans | yes (iLO duty cycle %, `ipmi_fan_speed_ratio`) | yes, via HP WMI (`hp-wmi-sensors`) | iLO / hwmon |
| Power draw | yes | no | iLO (DCMI), ACPI power meter |

Why from the hosts: Talos runs in VMs, and a VM cannot see the host's
sensors. The one exception is the RX 470: it is passed through to
talos-worker-02, so only that VM can read it, and the cluster's own
node-exporter does (job `node-exporter`, instance `talos-worker-02`).

## What needs doing on the hosts

CPU, disk and RX 470 temperatures need nothing new: the existing exporters
(docs/proxmox-disk-monitoring.md) already collect them.

For hp-gpu's iLO sensors (memory, board, PSU, fans, power), re-run the
installer on hp-gpu. It adds `ipmi_exporter` (port 9290) only on hosts whose
SMBIOS lists a BMC, reads it in-band through `/dev/ipmi0` (no iLO password, no
network access to the iLO), and prints the hwmon sensor chips each host has:

```bash
curl -fsSLO https://raw.githubusercontent.com/antodoms/homelab/main/scripts/proxmox-monitoring/install-exporters.sh
bash install-exporters.sh              # all three; only hp-gpu gets ipmi_exporter
```

It restarts only the exporters, not the host or any VM. Prometheus scrapes the
hosts listed in `proxmoxIpmiHosts` (values.yaml, names only; addresses come
from SOPS as before). If the Proxmox firewall is on, allow TCP 9290 from the
cluster nodes too.

### Z440 memory temperatures (optional, not automatic)

The Z440 has no BMC. DIMM temperature sensors, if the board wires them to the
SMBus, appear only after probing with lm-sensors:

```bash
apt-get install -y lm-sensors
sensors-detect --auto     # probes the SMBus; answer defaults
sensors                   # look for jc42 entries
```

If `jc42` shows up, add it to `/etc/modules` so it loads at boot; the
dashboard's memory panel picks it up by itself. If not, the board doesn't
expose them.

If the installer says `0 temperature sensors from the BMC`, FreeIPMI is
missing (older installer versions skipped it when `apt-get update` failed,
e.g. on the pve-enterprise repo without a subscription). Fix by hand:
`apt-get install -y freeipmi-tools && systemctl restart ipmi_exporter`.

## Checking it works

- Prometheus -> Status -> Targets: `proxmox-ipmi` (1 target, hp-gpu) UP.
- `node_hwmon_chip_names{job="proxmox-node"}` lists the chips per host.
- `ipmi_temperature_celsius{host="hp-gpu"}` lists iLO sensors
  (names like `02-CPU 1`, `04-P1 DIMM 1-6`, `01-Inlet Ambient`).
