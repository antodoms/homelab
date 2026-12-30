#!/usr/bin/env bash
# Replace Wazuh's chart-default passwords with random ones, written straight
# into the SOPS file (docs/wazuh.md). Run from proxmox-talos via make:
#
#   make wazuh-passwords            # refuses if any of the keys is already set
#   make wazuh-passwords FORCE=1    # replace them all (rotation)
#
# Nothing secret is printed: passwords and bcrypt hashes go from this script
# into `sops set` and nowhere else. Needs sops 3.9+ and htpasswd (built into
# macOS) or python3 with the bcrypt module.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SOPS_FILE="${SOPS_FILE:-$REPO_ROOT/config/secrets/homelab.enc.yaml}"
FORCE="${FORCE:-}"

log() { printf '\033[1;34m==> %s\033[0m\n' "$*" >&2; }
die() { printf '\033[1;31mSTOP: %s\033[0m\n' "$*" >&2; exit 1; }

command -v sops >/dev/null || die "sops is not installed"
# `sops set` arrived in 3.9.0. Older sops reads "set" as a file name and fails
# with "config file not found" or "no matching creation rules"; its legacy
# --set flag can't add new nested keys.
sops_ver="$(sops --version 2>/dev/null | awk 'NR==1 {print $2}')"
IFS=. read -r sv_major sv_minor _ <<<"$sops_ver"
if ! [[ "$sv_major" =~ ^[0-9]+$ && "$sv_minor" =~ ^[0-9]+$ ]] \
   || [ "$sv_major" -lt 3 ] || { [ "$sv_major" -eq 3 ] && [ "$sv_minor" -lt 9 ]; }; then
  die "sops ${sops_ver:-unknown} is too old: need 3.9 or later (brew upgrade sops)"
fi
[ -f "$SOPS_FILE" ] || die "$SOPS_FILE not found"

# Keys this script owns. Paths are sops index syntax.
IDX_PW='["wazuh"]["indexer"]["cred"]["password"]'            # admin (manager/filebeat)
IDX_HASH='["wazuh"]["indexer"]["cred"]["passwordHash"]'
DASH_PW='["wazuh"]["dashboard"]["cred"]["password"]'         # kibanaserver (dashboard)
DASH_HASH='["wazuh"]["dashboard"]["cred"]["passwordHash"]'
API_PW='["wazuh"]["wazuh"]["apiCred"]["password"]'           # wazuh-wui (manager API)
AUTHD_PW='["wazuh"]["wazuh"]["authd"]["pass"]'               # agent enrolment
GRAFANA_HASH='["wazuh"]["indexer"]["grafanaReader"]["passwordHash"]'
GRAFANA_PW='["kube-prometheus-stack"]["grafana"]["envRenderSecret"]["WAZUH_INDEXER_GRAFANA_PASSWORD"]'
ALL_KEYS=("$IDX_PW" "$IDX_HASH" "$DASH_PW" "$DASH_HASH" "$API_PW" "$AUTHD_PW" "$GRAFANA_HASH" "$GRAFANA_PW")

# Letters and digits only: the values end up unquoted in shell env and YAML
# files inside the pods, where symbols can break things.
# (head first, so nothing in the pipe dies of SIGPIPE under pipefail.)
gen() {
  local n="${1:-32}" s=""
  while [ "${#s}" -lt "$n" ]; do
    s+="$(head -c 256 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9')"
  done
  printf '%s' "${s:0:$n}"
}

# bcrypt, cost 12 ($2y$, which the OpenSearch security plugin accepts).
# The password goes in on stdin, never on a command line.
bcrypt_hash() {
  local h
  if command -v htpasswd >/dev/null; then
    h="$(printf '%s' "$1" | htpasswd -niBC 12 "" | tr -d ':\n')"
  elif python3 -c 'import bcrypt' 2>/dev/null; then
    h="$(printf '%s' "$1" | python3 -c 'import sys,bcrypt; print(bcrypt.hashpw(sys.stdin.buffer.read(), bcrypt.gensalt(12)).decode())')"
  else
    die "need htpasswd or python3 with bcrypt to make password hashes"
  fi
  [[ "$h" == \$2[aby]\$12\$* ]] || die "could not make a bcrypt hash"
  printf '%s' "$h"
}

has_key() { sops --decrypt --extract "$1" "$SOPS_FILE" >/dev/null 2>&1; }

# Values are plain letters/digits/bcrypt characters, so a JSON string is just
# the value in double quotes. `sops set` uses the keys already recorded in
# the file, so it works from any folder without .sops.yaml.
put() { sops set "$SOPS_FILE" "$1" "\"$2\""; }

log "Checking $SOPS_FILE"
sops --decrypt "$SOPS_FILE" >/dev/null || die "cannot decrypt the SOPS file (keys?)"
existing=()
for k in "${ALL_KEYS[@]}"; do has_key "$k" && existing+=("$k"); done
if [ "${#existing[@]}" -gt 0 ] && [ -z "$FORCE" ]; then
  printf '    already set: %s\n' "${existing[@]}" >&2
  die "some Wazuh password keys exist already; run with FORCE=1 to replace all of them"
fi

admin_pw="$(gen 32)"
kibana_pw="$(gen 32)"
grafana_pw="$(gen 32)"
authd_pw="$(gen 32)"
# Wazuh API rule: 8-64 chars with upper, lower, digit and one of .*+?-
api_pw="Wz9.$(gen 32)"

log "Writing new Wazuh passwords and hashes (values are not shown)"
put "$IDX_PW" "$admin_pw";        put "$IDX_HASH" "$(bcrypt_hash "$admin_pw")"
put "$DASH_PW" "$kibana_pw";      put "$DASH_HASH" "$(bcrypt_hash "$kibana_pw")"
put "$API_PW" "$api_pw"
put "$AUTHD_PW" "$authd_pw"
put "$GRAFANA_PW" "$grafana_pw";  put "$GRAFANA_HASH" "$(bcrypt_hash "$grafana_pw")"
unset admin_pw kibana_pw grafana_pw authd_pw api_pw

for k in "${ALL_KEYS[@]}"; do has_key "$k" || die "missing after write: $k"; done
log "Done. All ${#ALL_KEYS[@]} keys are set. Next (docs/wazuh.md):"
cat >&2 <<'EOF'
    git diff --stat     # only config/secrets/homelab.enc.yaml should change
    git add config/secrets/homelab.enc.yaml   # from the repo root
    git commit -m "rotate wazuh passwords" && git push
EOF
