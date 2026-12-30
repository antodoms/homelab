# Homelab Kubernetes Cluster

A GitOps-managed Kubernetes homelab on Proxmox with Talos Linux, provisioned
with Terraform and deployed by ArgoCD.

## Architecture

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                Kubernetes cluster (Talos v1.9.2 / Kubernetes v1.32.0)        │
│                                                                              │
│  ┌──────────────────────┐ ┌──────────────────────┐ ┌──────────────────────┐  │
│  │ hp-gpu (Proxmox)     │ │ hp-z-server-a        │ │ hp-z-server-b        │  │
│  │                      │ │ (Proxmox)            │ │ (Proxmox)            │  │
│  │ ┌──────────────────┐ │ │ ┌──────────────────┐ │ │ ┌──────────────────┐ │  │
│  │ │ talos-worker-00  │ │ │ │ talos-worker-02  │ │ │ │ talos-worker-06  │ │  │
│  │ │ VM 300           │ │ │ │ VM 302           │ │ │ │ VM 303           │ │  │
│  │ │ 24 vCPU / 144 GB │ │ │ │ 16 vCPU / 72 GB  │ │ │ │ 16 vCPU / 48 GB  │ │  │
│  │ │ ctrl plane       │ │ │ │ ctrl plane       │ │ │ │ ctrl plane       │ │  │
│  │ │ + storage        │ │ │ │ + storage        │ │ │ │ + storage        │ │  │
│  │ └──────────────────┘ │ │ │ + RX 470 GPU     │ │ │ └──────────────────┘ │  │
│  │                      │ │ └──────────────────┘ │ │                      │  │
│  └──────────────────────┘ └──────────────────────┘ └──────────────────────┘  │
│                                                                              │
│  Every node runs etcd, the control plane, workloads and a Mayastor pool.    │
│  Cluster VIP, LB range, gateway: in SOPS (network.*), not in Git.           │
│  Domain: *.homelab.home                                                      │
│                                                                              │
│  ┌──────────────┐ ┌──────────────┐ ┌───────────────┐ ┌────────────────────┐  │
│  │ Networking   │ │ GitOps       │ │ Storage       │ │ Security           │  │
│  │ MetalLB      │ │ ArgoCD       │ │ OpenEBS       │ │ Falco ─> Wazuh     │  │
│  │ Envoy Gateway│ │ Image Updater│ │  Mayastor     │ │ cert-manager       │  │
│  │              │ │ Reloader     │ │ NFS (NAS)     │ │ trust-manager      │  │
│  └──────────────┘ └──────────────┘ └───────────────┘ └────────────────────┘  │
│  ┌──────────────────────┐ ┌───────────────┐ ┌──────────────────────────────┐  │
│  │ Observability        │ │ AI            │ │ Applications                 │  │
│  │ Prometheus, Grafana, │ │ Ollama (GPU)  │ │ Media server (*arr apps)     │  │
│  │ Alertmanager         │ │ LibreChat     │ │ AdGuard                      │  │
│  │ Loki + Alloy         │ │ HolmesGPT     │ │ Claude agent                 │  │
│  │ OpenTelemetry, VPA   │ │               │ │ CloudNativePG operator       │  │
│  └──────────────────────┘ └───────────────┘ └──────────────────────────────┘  │
└──────────────────────────────────────────────────────────────────────────────┘

  Infrastructure as code
  ──────────────────────
  Packer ─> Talos VM template ─> Terraform ─> Proxmox VMs ─> Talos config,
            Talos images (Image Factory) and bootstrap ─> ArgoCD

  SOPS + AWS KMS ─> encrypted secrets ─> ArgoCD helm-secrets

  git push ─> ArgoCD App of Apps (chart/) ─> one Application per addon ─> auto sync
```

Hardware (CPUs, RAM, disks, free slots, PSUs) is documented in
[docs/hardware.md](docs/hardware.md).

## Nodes

The cluster has three Talos VMs, one per Proxmox server. Each one is a
control plane node that also runs workloads and holds Mayastor storage, so
etcd has three members and every volume can keep three copies.

| Node | Proxmox server | VM | vCPU / RAM | Extras |
|------|----------------|----|------------|--------|
| talos-worker-00 | hp-gpu | 300 | 24 / 144 GB | |
| talos-worker-02 | hp-z-server-a | 302 | 16 / 72 GB | RX 470 passed through, `siderolabs/amdgpu` extension |
| talos-worker-06 | hp-z-server-b | 303 | 16 / 48 GB | |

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
pool, so app writes no longer cross the network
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

### AI

| Component | Version | Description |
|-----------|---------|-------------|
| Ollama | 0.40.26 | LLM server on the RX 470 (Vulkan) on talos-worker-02 ([docs](docs/ollama-gpu.md)) |
| LibreChat | v0.9.0 | Chat page for Ollama at `ai.homelab.home`, home network only ([docs](docs/librechat.md)) |
| HolmesGPT | 0.45.0 | AI troubleshooting agent the Claude agent can query |
| Claude agent | - | In-cluster Claude Code Remote Control server with read-only cluster access ([docs](docs/claude-agent.md)) |

### Data and applications

| Component | Version | Description |
|-----------|---------|-------------|
| Media Server Operator | - | Sonarr, Radarr, Prowlarr, SABnzbd, Transmission, MediaFusion, with Configarr ([config](docs/media-server-config.md)), Plex ([docs](docs/plex.md)) |
| AdGuard | - | DNS-level ad blocking |
| CloudNativePG | 0.28.3 | PostgreSQL operator |

Plex runs on the NAS, not in the cluster.

### Disabled addons

These charts are kept in `addons/` but switched off in `chart/values.yaml`:
Cilium, ingress-nginx (replaced by Envoy Gateway), Kubeshark, Docker
Registry, local-path-storage, Talos CCM, OpenObserve and its collector, and
Homebridge (still a Proxmox LXC for now).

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

```
  Packer               Terraform (proxmox-talos/)            ArgoCD
    │                          │                               │
    ▼                          ▼                               ▼
 Build Talos         Provision VMs on the               Sync App of Apps
 VM template         3 Proxmox hosts                    from chart/
                               │                               │
                     Talos machine config +             One Application
                     Image Factory schematic            per enabled addon
                     per node (extensions)              in addons/
                               │                               │
                     Bootstrap cluster,                 Auto-heal and
                     install ArgoCD via Helm            prune on drift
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

```
  Kernel syscalls
        │ eBPF
        ▼
  ┌──────────┐   alerts   ┌───────────────┐   syslog 514/tcp   ┌───────────────┐
  │  Falco   │ ─────────> │ Falcosidekick │ ─────────────────> │ Wazuh manager │
  │ DaemonSet│            └──────┬────────┘                    └──────┬────────┘
  └──────────┘                   │                                    │
                                 ▼                                    ▼
                           Alertmanager                        Wazuh indexer ──> Wazuh dashboard
                           (Telegram)                                 │          wazuh.homelab.home
                                                                      └──> Grafana "Wazuh" datasource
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
| [hardware.md](docs/hardware.md) | Servers, RAM, disks, free slots |
| [ollama-gpu.md](docs/ollama-gpu.md) | GPU passthrough and Ollama |
| [librechat.md](docs/librechat.md) | LibreChat setup and SOPS keys |
| [wazuh.md](docs/wazuh.md) | Wazuh passwords and sign-in |
| [media-server-config.md](docs/media-server-config.md) | What restores the media apps |
| [claude-agent.md](docs/claude-agent.md) | In-cluster Claude agent |
| [network-addresses.md](docs/network-addresses.md) | Where IPs live (SOPS) |
