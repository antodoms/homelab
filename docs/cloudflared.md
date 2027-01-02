# Cloudflare Tunnel in the cluster

`addons/cloudflared` runs the Cloudflare Tunnel connector in the cluster
instead of in VM 106 on hp-z-server-a.

- Image: `cloudflare/cloudflared` (pinned in `addons/cloudflared/values.yaml`).
- The tunnel is **managed in the Cloudflare dashboard** (Zero Trust >
  Networks > Tunnels > the tunnel > Public Hostnames). VM 106 runs
  `cloudflared tunnel run --token ...`, so the public hostnames and the
  services they point to live in Cloudflare, not in a local config file and
  not in this repo. Public hostnames stay out of the repo.
- Two connectors (pods) on different nodes, never on talos-worker-00
  (docs/critical-apps.md), with a PodDisruptionBudget so a node drain keeps one
  up. Pods run as non-root with a read-only root filesystem and no
  ServiceAccount token.
- Connectors of one tunnel can run in several places at once. Cloudflare
  sends each request to one of the connectors that are up. That is what makes
  the move free of downtime: the cluster connectors join first, then VM 106
  is switched off.

## What the pods can reach

A service in the dashboard such as `http://<address>:80` is fetched from the
pod, so it must be reachable from the cluster. Addresses on the home network
work (pods leave through the node), and so do cluster names like
`http://wordpress.wordpress.svc.cluster.local`. Cilium is off, so no
NetworkPolicy limits what cloudflared can reach; it has the same reach as VM
106 had.

## 1. SOPS key

Copy the token out of VM 106 without printing it to the screen or chat. On
your Mac:

```sh
ssh <you>@<vm-106> "sudo systemctl cat cloudflared" \
  | sed -nE 's/.*--token ([^ ]+).*/\1/p' > /tmp/tunnel-token && chmod 600 /tmp/tunnel-token
wc -c /tmp/tunnel-token   # a few hundred bytes, not 0
```

Then `sops config/secrets/homelab.enc.yaml` and add:

```yaml
cloudflared:
  token: "<contents of /tmp/tunnel-token>"
```

and `rm /tmp/tunnel-token`. Until the key is set, the `cloudflared` ArgoCD app
shows a render error that names it, and nothing is deployed.

## 2. Check the cluster connectors

```sh
kubectl -n cloudflared get pods -o wide        # 2/2 Running, on two different nodes, not talos-worker-00
kubectl -n cloudflared logs deploy/cloudflared | grep -i "registered tunnel connection"
```

The dashboard's tunnel page now lists three connectors: VM 106 plus the two
pods. Open each public hostname in a browser. If one fails only some of the
time, the pods can't reach its service: fix that before step 3.

## 3. Switch off VM 106

On hp-z-server-a:

```sh
qm shutdown 106 && qm set 106 --onboot 0
```

The dashboard shows two connectors. Check each public hostname again.

Rollback: `qm start 106` (it serves again at once), and set
`cloudflared.enable: false` in `chart/values.yaml` if the pods should stop.
Keep VM 106 for about a week; deleting it needs a separate yes.

## Rotating the token

Dashboard > the tunnel > Refresh token, put the new one in SOPS as in step 1.
The pods restart on their own (the Secret's checksum is in the pod template).
VM 106, if still running, stops connecting after a refresh.
