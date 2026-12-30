# UniFi controller in the cluster

`addons/unifi` runs the UniFi Network Application (the controller for the two
UniFi access points) in the cluster instead of in LXC container 107 on hp-gpu.

- Image: `lscr.io/linuxserver/unifi-network-application` (pinned in
  `addons/unifi/values.yaml`). The UniFi software is Ubiquiti's own (free,
  closed source); nothing open source can manage the APs.
- Database: its own MongoDB 8.0 StatefulSet (`unifi-mongodb`), on
  `mayastor-sc`. UniFi 9.0 and later support MongoDB 8.0.
- Web UI: **https://unifi.homelab.home**, through Envoy Gateway like Grafana
  and ArgoCD, home network only. UniFi only serves HTTPS with a self-signed
  certificate, so the route goes through an Envoy `Backend` that skips the
  check on that hop (`extensionApis.enableBackend` in
  `addons/envoy-gateway/values.yaml`). Sign-in is UniFi's own admin account;
  self-hosted UniFi has no OIDC, so Zoho can't be used here.
- Devices: the `unifi-devices` LoadBalancer service on a **fixed** MetalLB
  address (SOPS `network.unifi_ip`) with inform (8080/tcp), STUN (3478/udp),
  discovery (10001/udp), speed test (6789/tcp), and 8443 as a way into the UI
  when the gateway is down. The APs inform to
  `http://<unifi_ip>:8080/inform`, and that never changes when the pod moves.

Wi-Fi keeps working while no controller is reachable: the APs keep their last
config. Only stats, the guest portal and config changes need the controller.

## 1. SOPS keys

`sops config/secrets/homelab.enc.yaml`, then add:

```yaml
network:
  # ...existing keys...
  unifi_ip: "<a free address inside cluster_lb_ip_range>"
unifi:
  secrets:
    mongoRootPassword: "<openssl rand -hex 24>"
    mongoPassword: "<openssl rand -hex 24>"
```

Use hex passwords: the UniFi image needs special characters URL-encoded.
To find a free address, list the ones in use:
`kubectl get svc -A --field-selector spec.type=LoadBalancer`.

Until these are set, the `unifi` ArgoCD app shows a render error that names
the missing key, and nothing is deployed.

## 2. Check the old controller's version

```sh
# Proxmox shell on hp-gpu
pct exec 107 -- dpkg-query -W unifi
```

A backup restores only into the same or a newer version. The cluster runs
10.6.x; if the LXC is newer than that, bump the image tag first.

## 3. Deploy and wait

Merge the PR, then:

```sh
kubectl -n unifi get pods,pvc,svc
kubectl -n unifi logs sts/unifi -f   # first start takes a few minutes
```

`unifi-devices` must show the `unifi_ip` address under EXTERNAL-IP.
Open https://unifi.homelab.home: the setup wizard appears. **Don't** create a
new site in it.

## 4. Move the settings

1. Old controller (LXC 107): Settings > Control Plane > Backups (on older
   versions Settings > System > Backups) > Download. Settings only is enough;
   pick a few days of history if you want the stats.
2. New controller: in the wizard choose **Restore from a backup** and upload
   the `.unf` file. It restarts; sign in with the old admin account.
3. New controller: Settings > System > Advanced (or Device Updates and
   Settings) > **Inform Host Override**: on, host = `<unifi_ip>`. Without this
   it would tell the APs its pod address, which they can't reach.

The new controller now has the APs' adoption keys, so they show as offline
there, not as new devices.

## 5. Point the APs at it

Old controller: set the same **Inform Host Override** = `<unifi_ip>` and
save. It pushes the new inform address to both APs; within a minute or two
they show **Online** in the new controller (no re-adoption, no reset).

If an AP stays offline, SSH into it with the device SSH credentials (new
controller: Settings > System > Advanced > Device SSH Authentication) and run:

```sh
set-inform http://<unifi_ip>:8080/inform
```

## 6. Retire the LXC

When both APs are Online in the new controller:

```sh
pct stop 107
pct set 107 --onboot 0
```

Keep container 107 for a while as the rollback. Deleting it is a separate
step.

New devices: point them with `set-inform` as above, or add a DNS record
`unifi` -> `<unifi_ip>` so the APs' default `http://unifi:8080/inform` finds
it.

## Rollback

```sh
pct set 107 --onboot 1 && pct start 107
```

Then in the new controller set Inform Host Override to the LXC's address (or
`set-inform http://<lxc address>:8080/inform` on each AP). Wi-Fi stays up the
whole time.

## Backups

UniFi writes autobackups to `/config/data/backup/autobackup` on the `config`
volume (Settings > Control Plane > Backups sets how often). Download one now
and then; Mayastor's copies are not a backup.
