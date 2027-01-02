# Homelab Kubernetes Cluster

A GitOps-managed Kubernetes homelab on Proxmox with Talos Linux, provisioned
with Terraform and deployed by ArgoCD.

## Architecture

```mermaid
flowchart TB
  subgraph cluster["Kubernetes cluster: Talos v1.9.2, Kubernetes v1.32.0, *.homelab.home"]
    direction TB
    subgraph nodes["Nodes: each is control plane + workloads + Mayastor storage"]
      direction LR
      subgraph hpgpu["hp-gpu (Proxmox)"]
        w00["talos-worker-00<br/>VM 300<br/>24 vCPU / 80 GB<br/>no critical apps"]
      end
      subgraph za["hp-z-server-a (Proxmox)"]
        w02["talos-worker-02<br/>VM 302<br/>16 vCPU / 72 GB<br/>RX 470 GPU"]
      end
      subgraph zb["hp-z-server-b (Proxmox)"]
        w06["talos-worker-06<br/>VM 303<br/>16 vCPU / 48 GB"]
      end
    end
    subgraph addons["Addons (ArgoCD Applications)"]
      direction LR
      net["Networking<br/>MetalLB<br/>Envoy Gateway"]
      gitops["GitOps<br/>ArgoCD<br/>Image Updater<br/>Reloader"]
      storage["Storage<br/>OpenEBS Mayastor<br/>NFS (NAS)"]
      sec["Security<br/>Falco to Wazuh<br/>cert-manager<br/>trust-manager"]
      sched["Scheduling<br/>Descheduler<br/>VPA"]
      obs["Observability<br/>Prometheus, Grafana,<br/>Alertmanager<br/>Loki + Alloy<br/>OpenTelemetry"]
      ai["AI<br/>llama.cpp (GPU)<br/>LibreChat + code sandbox<br/>HolmesGPT"]
      apps["Applications<br/>Media server (*arr apps)<br/>AdGuard, Homebridge,<br/>UniFi controller<br/>Claude agent<br/>CloudNativePG operator"]
    end
  end
  nodes -- run --> addons
  nas[("ASUSTOR NAS<br/>media, backups, Plex")]
  cluster -- NFS --- nas
```

### Infrastructure as code

```mermaid
flowchart LR
  packer["Packer"] --> template["Talos VM template"]
  template --> tf["Terraform<br/>(proxmox-talos/)"]
  tf --> vms["Proxmox VMs"]
  vms --> talos["Talos config, images<br/>(Image Factory) and bootstrap"]
  talos --> argocd["ArgoCD"]
  sops["SOPS + AWS KMS"] --> secrets["Encrypted secrets"]
  secrets --> helmsecrets["ArgoCD helm-secrets"]
  push["git push"] --> appofapps["App of Apps (chart/)"]
  appofapps --> perapp["One Application per addon"]
  perapp --> sync["Auto sync"]
```

Hardware (CPUs, RAM, disks, free slots, PSUs) is documented in
[docs/hardware.md](docs/hardware.md).

## Nodes

The cluster has three Talos VMs, one per Proxmox server. Each one is a
control plane node that also runs workloads and holds Mayastor storage, so
etcd has three members and every volume can keep three copies.

| Node | Proxmox server | VM | vCPU / RAM | Extras |
|------|----------------|----|------------|--------|
| talos-worker-00 | hp-gpu | 300 | 24 / 80 GB | No critical apps ([docs](docs/critical-apps.md)) |
| talos-worker-02 | hp-z-server-a | 302 | 16 / 72 GB | RX 470 passed through, `siderolabs/amdgpu` extension |
| talos-worker-06 | hp-z-server-b | 303 | 16 / 48 GB | |

The hosts have 96 GB (hp-gpu) and 128 GB (each Z440) of RAM; the rest runs
the other Proxmox guests. Proxmox VM sizes are changed by hand (`qm set`):
the Terraform VM modules ignore changes, so `mem` in `homelab.json` is kept
in step with Proxmox but doesn't resize anything.

The `worker` in the hostnames is historical: the nodes were promoted from
workers when the cluster was consolidated from nine VMs to three
([docs/talos-consolidation.md](docs/talos-consolidation.md)).

The node list, sizes, Talos version and per-node extensions live in
[config/vars/homelab.json](config/vars/homelab.json).

## Stack

Chart versions are from each addon's `Chart.yaml`; Renovate keeps them up to
date.

### Infrastructure

| Component | Version | Description |
|-----------|---------|-------------|
| Proxmox VE | - | Hypervisor on 3 physical servers |
| Talos Linux | v1.9.2 | Immutable, API-managed Kubernetes OS |
| Kubernetes | v1.32.0 | Container orchestration |
| Packer | - | Builds the Talos VM template for Proxmox |
| Terraform | >= 1.7 | Proxmox VMs, Talos machine config and images, ArgoCD bootstrap |

### Networking

| Component | Version | Description |
|-----------|---------|-------------|
| MetalLB | - | Bare-metal LoadBalancer (kustomize) |
| Envoy Gateway | 1.10.1 | Gateway API controller, serves `*.homelab.home` |

### GitOps

| Component | Version | Description |
|-----------|---------|-------------|
| ArgoCD | 9.5.22 | GitOps continuous delivery, App of Apps |
| ArgoCD Image Updater | 1.1.5 | Automated container image updates |
| Reloader | 2.2.21 | Restarts workloads when their Secrets or ConfigMaps change |

### Storage

| Component | Version | Description |
|-----------|---------|-------------|
| OpenEBS Mayastor | 4.4.0 | Replicated block storage (3 copies) on every node |
| NFS | - | ASUSTOR NAS: media library and backups |

Mayastor pools are moving from disks on the NAS to each server's local ZFS
pool, so app writes no longer cross the network. talos-worker-00 and
talos-worker-02 are moved; talos-worker-06 is next now that hp-z-server-b's
mirror is repaired
([docs/storage-local-disks.md](docs/storage-local-disks.md)). Disk health on
the Proxmox hosts is monitored as described in
[docs/proxmox-disk-monitoring.md](docs/proxmox-disk-monitoring.md).

### Security

| Component | Version | Description |
|-----------|---------|-------------|
| Falco | 8.0.5 | Runtime syscall detection via eBPF |
| Wazuh | 1.0.23 | SIEM: manager, indexer and dashboard, fed by Falco ([docs](docs/wazuh.md)) |
| cert-manager | v1.20.5 | TLS certificates |
| trust-manager | 0.22.1 | CA bundle distribution |

Sign-in to ArgoCD, Grafana, Wazuh and LibreChat goes through Zoho SSO.

### Observability

| Component | Version | Description |
|-----------|---------|-------------|
| Kube Prometheus Stack | 84.4.0 | Prometheus, Grafana (main dashboard), Alertmanager to Telegram |
| Loki + Alloy | 7.7.0 / 1.16.1 | Cluster-wide logs (14 days), queried from Grafana |
| Metrics Server | 3.14.0 | Resource metrics for `kubectl top`, HPA and VPA |
| OpenTelemetry Operator | 0.111.0 | Collector lifecycle management |
| VPA | 4.11.0 | Vertical Pod Autoscaler |

### Scheduling

| Component | Version | Description |
|-----------|---------|-------------|
| Descheduler | 0.32.2 | Evens out pods across the three nodes every 10 minutes ([docs](docs/descheduler.md)) |
| Critical-apps rule | - | Home network, front door, Argo CD, monitoring, logs and security apps never run on talos-worker-00, which gets switched off ([docs](docs/critical-apps.md)) |

### AI

| Component | Version | Description |
|-----------|---------|-------------|
| llama.cpp | b11749 | Shared LLM server on the RX 470 (Vulkan) on talos-worker-02, router mode with `qwen3.5-4b` (default, reads photos), `qwen3.5-9b` (reads photos) and `gpt-oss-20b` (text only, GPU + RAM) ([docs](docs/llama-cpp-gpu.md)) |
| LibreChat | v0.9.0 | Chat page for llama.cpp at `ai.homelab.home`, home network only, with artifacts, chat search (Meilisearch) and document search (RAG API, embeddings server, pgvector) ([docs](docs/librechat.md)) |
| Code sandbox | 0.2.0 | Lets the homelab chat write and run its own Python/bash, fetch public web pages, read this repo and open pull requests you review; no personal data leaves the home ([docs](docs/sandbox.md), [GitHub](docs/homelab-chat-github.md)) |
| HolmesGPT | 0.45.0 | AI troubleshooting agent the Claude agent can query, on the shared llama.cpp |
| Claude agent | - | In-cluster Claude Code Remote Control server with read-only cluster access ([docs](docs/claude-agent.md)) |

### Data and applications

| Component | Version | Description |
|-----------|---------|-------------|
| Media Server Operator | - | Sonarr, Radarr, Prowlarr, SABnzbd, Transmission, MediaFusion, with Configarr ([config](docs/media-server-config.md)) |
| AdGuard | - | DNS-level ad blocking |
| Homebridge | legacy-2026-12-22 (1.11) | HomeKit bridge with the node's network, UI at `homebridge.homelab.home` ([docs](docs/homebridge.md)) |
| UniFi Network Application | 10.6.111 | Controller for the UniFi access points, with its own MongoDB ([docs](docs/unifi.md)) |
| cloudflared | 2026.12.2 | Cloudflare Tunnel connector, 2 pods; public hostnames are managed in the Cloudflare dashboard ([docs](docs/cloudflared.md)) |
| KubeVirt + CDI | 1.10.0 / 1.67.0 | Real VMs inside the cluster, disks on Mayastor ([docs](docs/kubevirt.md)) |
| CloudNativePG | 0.28.3 | PostgreSQL operator |
| MongoDB backup | mongo 8.0.40 tools | Nightly `mongodump` of LibreChat, UniFi and MediaFusion to the NAS, 14 days kept ([docs](docs/mongodb-backup.md)) |

Plex runs on the NAS, not in the cluster. Homebridge and UniFi used to run in
LXC containers on hp-gpu; those are switched off and kept only as a
rollback.

### Disabled addons

These charts are kept in `addons/` but switched off in `chart/values.yaml`:
Cilium, ingress-nginx (replaced by Envoy Gateway), Kubeshark, Docker
Registry, local-path-storage, Talos CCM, and OpenObserve and its collector.

## Repository Structure

```
homelab/
├── addons/                 # One Helm chart per addon, wrapping an upstream chart
│   ├── argocd/             #   Chart.yaml (dependency) + values.yaml (overrides)
│   ├── falco/              #   Some addons have their own templates/ (e.g. HTTPRoute)
│   └── ...
├── chart/                  # App of Apps umbrella chart
│   ├── values.yaml         #   Central toggle: enable/disable each addon
│   └── templates/          #   One ArgoCD Application manifest per addon
├── config/
│   ├── secrets/            # SOPS-encrypted secrets (AWS KMS)
│   └── vars/               # Cluster config: nodes, versions, extensions, domain
├── proxmox-talos/          # Terraform: Proxmox VMs, Talos config and images, ArgoCD
│   ├── modules/            #   master-node/ and worker-node/ VM modules
│   └── bootstrap/          #   ArgoCD bootstrap Application + AppProject
├── aws-account/            # Terraform: KMS access for SOPS (ArgoCD, GitHub OIDC)
├── packer/                 # Talos + Ubuntu VM template builders
├── scripts/                # Talos apply guard, storage moves, Wazuh, Proxmox monitoring
├── docs/                   # Runbooks (see below)
└── modules/                # Shared Terraform modules
```

## How It Works

### Deployment flow

```mermaid
flowchart TB
  subgraph p["Packer"]
    p1["Build Talos VM template"]
  end
  subgraph t["Terraform (proxmox-talos/)"]
    t1["Provision VMs on the 3 Proxmox hosts"] --> t2["Talos machine config + Image Factory<br/>schematic per node (extensions)"]
    t2 --> t3["Bootstrap cluster,<br/>install ArgoCD via Helm"]
  end
  subgraph a["ArgoCD"]
    a1["Sync App of Apps from chart/"] --> a2["One Application per<br/>enabled addon in addons/"]
    a2 --> a3["Auto-heal and prune on drift"]
  end
  p1 --> t1
  t3 --> a1
```

### Changing nodes

Run Terraform from `proxmox-talos/` with `make`:

- `make plan` shows what will change.
- `make apply` is guarded by `scripts/talos/apply.sh`: it refuses to reboot
  more than one node per run, checks that all nodes are Ready, etcd has three
  members and every Mayastor volume is Online first, and takes backups.
- `make apply TALOS_NODE=<node>` upgrades one node (new Talos version or
  extensions). Details: [docs/talos-terraform.md](docs/talos-terraform.md).

Any change to `addons/argocd/values.yaml` shows up in `make plan` as an
in-place update of all three nodes, because ArgoCD is part of the Talos
config. That is expected.

### Adding a new addon

1. Create `addons/<name>/Chart.yaml` with the upstream Helm dependency
2. Create `addons/<name>/values.yaml` with overrides
3. Create `chart/templates/<name>.yaml` (ArgoCD Application)
4. Add the toggle to `chart/values.yaml`
5. Push to `main`; ArgoCD deploys it

### Security pipeline

```mermaid
flowchart LR
  kernel["Kernel syscalls"] -- eBPF --> falco["Falco<br/>DaemonSet"]
  falco -- alerts --> sidekick["Falcosidekick"]
  sidekick -- "syslog 514/tcp" --> manager["Wazuh manager"]
  sidekick --> am["Alertmanager<br/>(Telegram)"]
  manager --> indexer["Wazuh indexer"]
  indexer --> dashboard["Wazuh dashboard<br/>wazuh.homelab.home"]
  indexer --> grafana["Grafana<br/>Wazuh datasource"]
```

## Secrets Management

Secrets are encrypted with [SOPS](https://github.com/getsops/sops) + AWS KMS
in `config/secrets/homelab.enc.yaml`:

```bash
# Edit in place
sops config/secrets/homelab.enc.yaml
```

ArgoCD decrypts at sync time with the `helm-secrets` plugin, and Terraform
reads the same file. Network addresses (cluster VIP, LB range, gateway) are
kept there too ([docs/network-addresses.md](docs/network-addresses.md)): this
repo is public, so no server IPs go in Git.

## Docs

| Runbook | What it covers |
|---------|----------------|
| [talos-terraform.md](docs/talos-terraform.md) | Talos images and upgrades through Terraform |
| [talos-consolidation.md](docs/talos-consolidation.md) | How the cluster went from 9 VMs to 3 |
| [storage-local-disks.md](docs/storage-local-disks.md) | Moving Mayastor off the NAS |
| [proxmox-disk-monitoring.md](docs/proxmox-disk-monitoring.md) | ZFS and disk alerts from the Proxmox hosts |
| [server-temperatures.md](docs/server-temperatures.md) | CPU, GPU, memory and disk temperatures, fans and power per server |
| [hardware.md](docs/hardware.md) | Servers, RAM, disks, free slots |
| [llama-cpp-gpu.md](docs/llama-cpp-gpu.md) | GPU passthrough and llama.cpp |
| [librechat.md](docs/librechat.md) | LibreChat setup and SOPS keys |
| [wazuh.md](docs/wazuh.md) | Wazuh passwords and sign-in |
| [media-server-config.md](docs/media-server-config.md) | What restores the media apps |
| [claude-agent.md](docs/claude-agent.md) | In-cluster Claude agent |
| [network-addresses.md](docs/network-addresses.md) | Where IPs live (SOPS) |
| [homebridge.md](docs/homebridge.md) | Homebridge, and moving it in from the LXC |
| [cloudflared.md](docs/cloudflared.md) | Cloudflare Tunnel connector, and moving it in from VM 106 |
| [kubevirt.md](docs/kubevirt.md) | KubeVirt and CDI: VMs inside the cluster |
| [unifi.md](docs/unifi.md) | UniFi controller, and moving it in from the LXC |
| [ai-architecture.md](docs/ai-architecture.md) | How the homelab AI parts fit together, what reaches the internet |
| [sandbox.md](docs/sandbox.md) | Code sandbox and web tools for the homelab chat |
| [homelab-chat-github.md](docs/homelab-chat-github.md) | Homelab chat reads the repo and opens pull requests (GitHub App, ruleset) |
| [descheduler.md](docs/descheduler.md) | Keeping pods balanced across nodes |
| [mongodb-backup.md](docs/mongodb-backup.md) | Nightly MongoDB backups to the NAS, and restoring one |
| [critical-apps.md](docs/critical-apps.md) | Which apps stay off talos-worker-00, and why |
| [falco-wazuh.md](docs/falco-wazuh.md) | Falco events into Wazuh, and testing it |
