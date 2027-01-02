#!/usr/bin/env bash
# Installs node_exporter (host + ZFS pool health + hwmon temperatures),
# smartctl_exporter (per-disk SMART) and, on hosts with a BMC such as hp-gpu's
# iLO, ipmi_exporter (board/DIMM/PSU temperatures, fans, power) on the Proxmox
# hosts, so the in-cluster Prometheus can scrape them.
# See docs/proxmox-disk-monitoring.md and docs/server-temperatures.md.
#
# Run as root on any Proxmox host that can SSH to the others (e.g. hp-gpu):
#   bash install-exporters.sh                 # all three hosts
#   bash install-exporters.sh hp-z-server-b   # just one
#
# Safe to re-run: it upgrades/reinstalls the pinned versions and restarts them.
set -euo pipefail

if [ $# -gt 0 ]; then HOSTS=("$@"); else HOSTS=(hp-gpu hp-z-server-a hp-z-server-b); fi

NODE_EXPORTER_VERSION="1.13.1"
NODE_EXPORTER_SHA256="5c00c5234f1ee45900b25539a5a0ab82146a098c15c16a4ec3bc855b597a6477"
# 0.14.0, not 0.15.0: 0.15.0 never registers its new smartctl_verify_* (and
# scsi endurance) metrics, so /metrics returns HTTP 500 on any host with SAS
# disks (hp-gpu). Still unfixed upstream as of Dec 2026; re-check before bumping.
SMARTCTL_EXPORTER_VERSION="0.14.0"
SMARTCTL_EXPORTER_SHA256="875983cd27affc5a682401930e5a8eea3f06c325fe6d6a7228c5547d882685b3"
IPMI_EXPORTER_VERSION="1.11.1"
IPMI_EXPORTER_SHA256="cd69fbb70f827d7462f2b552cb8c3b7596543001af12e20dc9800097dc7bddfa"

remote_install() {
  cat <<EOF
set -euo pipefail
NE_V=${NODE_EXPORTER_VERSION}; NE_SHA=${NODE_EXPORTER_SHA256}
SC_V=${SMARTCTL_EXPORTER_VERSION}; SC_SHA=${SMARTCTL_EXPORTER_SHA256}
IE_V=${IPMI_EXPORTER_VERSION}; IE_SHA=${IPMI_EXPORTER_SHA256}
EOF
  cat <<'EOF'
command -v smartctl >/dev/null || { apt-get update -qq && apt-get install -y -qq smartmontools; }
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
cd "$tmp"

fetch() { # url sha256 tarball
  curl -fsSL -o "$3" "$1"
  echo "$2  $3" | sha256sum -c --quiet -
  tar xzf "$3"
}
fetch "https://github.com/prometheus/node_exporter/releases/download/v${NE_V}/node_exporter-${NE_V}.linux-amd64.tar.gz" "$NE_SHA" ne.tgz
fetch "https://github.com/prometheus-community/smartctl_exporter/releases/download/v${SC_V}/smartctl_exporter-${SC_V}.linux-amd64.tar.gz" "$SC_SHA" sc.tgz
install -m 0755 "node_exporter-${NE_V}.linux-amd64/node_exporter" /usr/local/bin/node_exporter
install -m 0755 "smartctl_exporter-${SC_V}.linux-amd64/smartctl_exporter" /usr/local/bin/smartctl_exporter

# node_exporter's default collectors include zfs (pool state), filesystem,
# diskstats and hwmon. Runs unprivileged; it only reads /proc and /sys.
id node_exporter >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin node_exporter
cat >/etc/systemd/system/node_exporter.service <<UNIT
[Unit]
Description=Prometheus node_exporter (homelab, scraped by k8s Prometheus)
After=network-online.target
Wants=network-online.target

[Service]
User=node_exporter
ExecStart=/usr/local/bin/node_exporter --web.listen-address=:9100
Restart=always
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT

# smartctl_exporter needs root to read SMART data from the raw devices.
# powermode-check=standby: never spins up a sleeping disk just to read SMART.
cat >/etc/systemd/system/smartctl_exporter.service <<UNIT
[Unit]
Description=Prometheus smartctl_exporter (homelab, scraped by k8s Prometheus)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/local/bin/smartctl_exporter --web.listen-address=:9633 \
  --smartctl.path=$(command -v smartctl) --smartctl.interval=120s \
  --smartctl.rescan=10m --smartctl.powermode-check=standby
Restart=always

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now node_exporter smartctl_exporter >/dev/null
systemctl restart node_exporter smartctl_exporter
sleep 5

echo "  IP(s):   $(hostname -I)"
echo "  pools:   $(curl -fsS localhost:9100/metrics | awk '/^node_zfs_zpool_state\{/ && $2==1 {print}' | sed -E 's/.*state="([^"]+)",zpool="([^"]+)".*/\2=\1/' | tr '\n' ' ')"
echo "  smartctl --scan:"; smartctl --scan | sed 's/^/    /'
# smartctl_exporter fills its cache on the first poll; give it a moment.
# On failure, show the exporter's own error (the HTTP 500 body names the bad
# metric) and its log, then fail this host only.
body=$(mktemp)
for _ in 1 2 3 4 5 6; do
  code=$(curl -sS -o "$body" -w '%{http_code}' localhost:9633/metrics || echo 000)
  n=$(awk '/^smartctl_devices /{print $2}' "$body")
  [ "$code" = 200 ] && [ -n "${n:-}" ] && [ "$n" != "0" ] && break
  sleep 5
done
if [ "$code" != 200 ]; then
  echo "  ERROR:   smartctl_exporter /metrics returned HTTP $code:"
  head -c 3000 "$body" | sed 's/^/    /'; echo
  echo "  smartctl_exporter log:"
  journalctl -u smartctl_exporter -n 30 --no-pager | sed 's/^/    /'
  exit 1
fi
echo "  disks:   ${n:-0} seen by smartctl_exporter"

# HP business machines (the Z440s) report fans and board temperatures through
# HP's sensor WMI object; the hp-wmi-sensors driver (read-only) turns them into
# hwmon. Load it now and at every boot where the BIOS offers that object.
if ls /sys/bus/wmi/devices/ 2>/dev/null | grep -qi '^8F1F6435-9F42-42C8-BADC-0E9424F20C9A'; then
  echo hp-wmi-sensors >/etc/modules-load.d/hp-wmi-sensors.conf
  modprobe hp-wmi-sensors || echo "  WARN:    hp-wmi-sensors did not load (see dmesg)"
fi

# Temperature sensors the host kernel already exposes (node_exporter's hwmon
# collector reads these; nothing to install). Read-only: no i2c probing.
echo "  hwmon:   $(cat /sys/class/hwmon/hwmon*/name 2>/dev/null | sort | uniq -c | awk '{printf "%s%s(x%s)", sep, $2, $1; sep=" "}')"

# ipmi_exporter, only where SMBIOS lists an IPMI device (a BMC such as iLO).
# It reads the BMC in-band through /dev/ipmi0 (FreeIPMI), so it needs root and
# the ipmi_si + ipmi_devintf modules. Nothing is sent over the network to the
# BMC and no BMC password is needed.
if dmidecode -t 38 2>/dev/null | grep -q 'IPMI Device Information'; then
  # apt-get update can fail on an unreachable repo (e.g. pve-enterprise
  # without a subscription, HTTP 401); the install can still work from the
  # other repos, so don't let that stop it. Without FreeIPMI the exporter
  # runs but reports no sensors, so fail loudly instead.
  if ! command -v ipmimonitoring >/dev/null; then
    apt-get update -qq || true
    apt-get install -y -qq freeipmi-tools || true
  fi
  command -v ipmimonitoring >/dev/null || { echo "  ERROR:   freeipmi-tools not installed (apt problem above?)"; exit 1; }
  printf 'ipmi_si\nipmi_devintf\n' >/etc/modules-load.d/ipmi-exporter.conf
  modprobe ipmi_si 2>/dev/null || true; modprobe ipmi_devintf
  fetch "https://github.com/prometheus-community/ipmi_exporter/releases/download/v${IE_V}/ipmi_exporter-${IE_V}.linux-amd64.tar.gz" "$IE_SHA" ie.tgz
  install -m 0755 "ipmi_exporter-${IE_V}.linux-amd64/ipmi_exporter" /usr/local/bin/ipmi_exporter
  mkdir -p /etc/ipmi_exporter
  # Local (in-band) collection only. sel is left out: reading the event log is
  # slow on iLO 4 and not needed for temperatures.
  cat >/etc/ipmi_exporter/ipmi_local.yml <<CFG
modules:
  default:
    collectors: [ipmi, dcmi, bmc, chassis]
CFG
  cat >/etc/systemd/system/ipmi_exporter.service <<UNIT
[Unit]
Description=Prometheus ipmi_exporter (homelab, scraped by k8s Prometheus)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/local/bin/ipmi_exporter --web.listen-address=:9290 \
  --config.file=/etc/ipmi_exporter/ipmi_local.yml
Restart=always

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable --now ipmi_exporter >/dev/null
  systemctl restart ipmi_exporter
  sleep 5
  m=$(curl -fsS localhost:9290/metrics || true)
  t=$(grep -c '^ipmi_temperature_celsius{' <<<"$m" || true)
  echo "  ipmi:    ipmi_exporter up, ${t} temperature sensors from the BMC"
  if [ "${t:-0}" = 0 ]; then
    echo "  ipmi collector status (1 = ok):"; grep -E '^ipmi_up' <<<"$m" | sed 's/^/    /'
    journalctl -u ipmi_exporter -n 10 --no-pager | sed 's/^/    /'
  fi
else
  echo "  ipmi:    no BMC on this host, ipmi_exporter not installed"
fi
EOF
}

failed=()
for h in "${HOSTS[@]}"; do
  echo "=== $h"
  if ! remote_install | ssh -o BatchMode=yes "$h" bash -s; then
    echo "  FAILED on $h (see above); carrying on with the other hosts."
    failed+=("$h")
  fi
done

echo
echo "Done. If not done yet, put these addresses in the SOPS file under"
echo "kube-prometheus-stack.proxmoxHosts (see docs/proxmox-disk-monitoring.md)."
echo "Don't paste them into Git in plain text."
if [ ${#failed[@]} -gt 0 ]; then
  echo
  echo "Failed: ${failed[*]}. Fix and re-run: bash install-exporters.sh ${failed[*]}"
  exit 1
fi
