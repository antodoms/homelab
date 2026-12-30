# Network addresses

This repo is public, so no home network address (node IPs, cluster VIP, load
balancer range, gateway, NAS, DNS server, Proxmox host) is kept in Git. They
live in the SOPS file `config/secrets/homelab.enc.yaml`, and scripts look them
up at run time. Examples in comments use the documentation range `192.0.2.0/24`.

## SOPS keys

```yaml
network:
  gateway_ip: "<LAN gateway>"
  cluster_vip: "<Talos API VIP>"            # cluster endpoint is https://<vip>:6443
  cluster_lb_ip_range: "<first>-<last>"     # MetalLB pool
  nfs_server: "<NAS>"                       # media / backups NFS server
  unifi_ip: "<one address in the pool>"     # UniFi controller for the APs
  node_addresses:                           # one entry per node in config/vars/homelab.json
    talos-worker-00: "<ip>"
    talos-worker-02: "<ip>"
    talos-worker-06: "<ip>"
adguard:
  config:
    localDnsServer: "<home DNS server>:53"  # answers for homelab.home
```

Edit with `sops config/secrets/homelab.enc.yaml`.

## Who reads them

| Value | Read by |
|-------|---------|
| `network.*` | Terraform (`proxmox-talos/data.tf`): Talos machine configs, Proxmox cloud-init, ArgoCD bootstrap values (MetalLB pool, NFS server, Mayastor nodes). |
| `network.unifi_ip` | ArgoCD `unifi` app (helm-secrets value file): fixed MetalLB address the access points inform to (docs/unifi.md). |
| `adguard.config.localDnsServer` | ArgoCD `adguard` app (helm-secrets value file). The chart fails to render without it, so ArgoCD keeps the running config. |
| `proxmox_url` | Terraform, and `scripts/consolidate/lib.sh` (SSH host for `pvesh` unless `PVE_SSH` is set). |

Node addresses in the scripts come from `kubectl get node` (InternalIP).

A node missing from `network.node_addresses` (and from the JSON) makes
`terraform plan` fail instead of changing its address. When adding a node, add
its address here before its entry in `config/vars/homelab.json`.

## Keep it that way

Don't put real addresses in files, commit messages, PR titles or descriptions,
or comments. Use names (`talos-worker-06`, "the NAS") or placeholders
(`<worker-06 IP>`).
