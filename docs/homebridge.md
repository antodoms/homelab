# Homebridge

Homebridge runs in the cluster as the ArgoCD app `homebridge`
(`addons/homebridge`, namespace `homebridge`). It used to run in LXC container
105 on hp-gpu.

## How it is set up

- **Network:** the pod uses the node's network (`hostNetwork`). HomeKit finds
  the bridge over mDNS, which only works on the home LAN itself, and iPhones and
  the home hub connect straight to the bridge port (51826 by default, plus one
  port per child bridge). If the pod moves to another node it announces its new
  address and Apple Home follows it.
- **Pod Security:** Talos enforces the `baseline` level by default, which
  forbids `hostNetwork`, so the namespace is labelled `privileged` (in
  `chart/templates/homebridge.yaml`). The container itself is not privileged.
- **Storage:** one 5Gi Mayastor volume (`homebridge-data`) at `/homebridge`.
  It holds `config.json`, `persist/` and `accessories/` (the HomeKit identity and
  pairings), `auth.json` (the UI login) and the plugins. The PVC has
  `Delete=false`, so ArgoCD never deletes it, even if the app is removed.
- **Version:** the `legacy` image (Homebridge 1.11, Node 24). The old
  container ran Homebridge 1.9.0 on Node 22.13.0, and its plugins are not
  checked against Homebridge 2. The first try used the normal image
  (Homebridge 2.6, Node 26) and the plugin install failed.
- **Plugins:** the image runs `npm install` from `/homebridge/package.json` at
  every start, so `node_modules` does not need to be copied. One npm error stops
  every plugin from installing. Before that, the `npm-overrides` init container
  writes `homebridge.npmOverrides` from `values.yaml` into the `overrides` of
  `package.json`. It holds one entry today:
  `homebridge-boschcontrolpanel_bgseries` pulls in the old Homebridge UI 4.x,
  whose `@homebridge/node-pty-prebuilt-multiarch` 0.11.14 has no build for
  Node 24 or later and fails to compile. Version 0.15.0 is prebuilt and works;
  the plugin never uses that package. Tested: the full plugin list from the old
  container installs and loads on Node 24 and 26 with this override, and fails
  without it.
- **UI:** `https://homebridge.<ingressDomain>` through the Envoy gateway, with
  Homebridge's own login.
- **One copy only:** one replica with the `Recreate` strategy. Two bridges with
  the same identity confuse Apple Home, so the old container must stay off.
- **Waits for its data:** with `waitForMigration: true` (the default) an init
  container waits until `/homebridge/.migrated` exists. An empty volume
  therefore never starts a new, unpaired bridge.
- The descheduler leaves the pod alone because it has a PVC.

## Moving the old install in (keeps the HomeKit pairing)

Do this only when all Mayastor volumes are Online.

1. Merge the PR. The pod starts and waits:

   ```sh
   kubectl -n homebridge get pods     # Init:0/1
   POD=$(kubectl -n homebridge get pod -l app.kubernetes.io/name=homebridge -o name)
   kubectl -n homebridge logs $POD -c wait-for-migration
   ```

2. In the Proxmox shell of hp-gpu, check where the data is. The apt package
   keeps it in `/var/lib/homebridge`:

   ```sh
   pct exec 105 -- sh -c 'ls -la /var/lib/homebridge; systemctl list-units "homebridge*" --no-pager'
   ```

   You should see `config.json`, `persist` and `accessories`. If not, stop here.

3. Still on hp-gpu: stop Homebridge in the container and keep it off. From
   here until step 6 HomeKit accessories show "No Response"; that is expected.

   ```sh
   pct exec 105 -- systemctl disable --now homebridge
   ```

4. On the Mac, stream the folder straight into a private backup file. Nothing
   is written on hp-gpu. The file holds the UI login, any plugin passwords or
   tokens in `config.json`, and the HomeKit pairing keys (`persist/`): anyone
   with it can control your accessories, so keep it private and out of the repo
   folder.

   ```sh
   umask 077
   mkdir -p -m 700 ~/homelab-backups/homebridge
   ssh root@<hp-gpu> 'pct exec 105 -- tar czf - -C /var/lib/homebridge --exclude=./node_modules .' \
     > ~/homelab-backups/homebridge/homebridge-105.tgz
   ls -l ~/homelab-backups/homebridge/                 # -rw------- only
   tar tzf ~/homelab-backups/homebridge/homebridge-105.tgz | grep -E 'config.json|persist/' | head
   ```

   If `ssh` from the Mac to hp-gpu doesn't work, run the tar in the hp-gpu
   shell instead with `umask 077` first and `> /root/homebridge-105.tgz`, copy
   it with `scp` into the same folder, and delete it on hp-gpu with
   `rm /root/homebridge-105.tgz` once Homebridge works in the cluster.

5. Back on hp-gpu, switch the container off for good:

   ```sh
   pct shutdown 105
   pct set 105 --onboot 0
   ```

6. On the Mac, copy the backup into the waiting pod and let it start:

   ```sh
   POD=$(kubectl -n homebridge get pod -l app.kubernetes.io/name=homebridge -o name)
   # empty the folder first, so nothing from an earlier try is left
   kubectl -n homebridge exec $POD -c wait-for-migration -- sh -c 'rm -rf /homebridge/* /homebridge/.[!.]* /homebridge/..?*; ls -la /homebridge'
   kubectl -n homebridge exec -i $POD -c wait-for-migration -- tar xzf - -C /homebridge < ~/homelab-backups/homebridge/homebridge-105.tgz
   kubectl -n homebridge exec $POD -c wait-for-migration -- sh -c 'ls -la /homebridge && touch /homebridge/.migrated'
   kubectl -n homebridge logs -f $POD -c homebridge
   ```

   The first start reinstalls the plugins (a few minutes). Done when the log
   says Homebridge is running and the accessories respond in the Home app.

7. If `config.json` pins a network interface (`"bind"` in `bridge`, or an
   `mdns` interface) from the container, such as `eth0`, remove it in the UI:
   the Talos nodes' interfaces have other names.

Container 105 stays on hp-gpu, switched off, until it is deleted in a separate
step. It still holds the same data, so it needs the same care as the backup.

## Sensitive data

- **Nothing goes to Git.** `config.json`, the UI login (`auth.json`), plugin
  credentials and the pairing keys (`persist/`) only live on the volume and in
  the private backup file. SOPS doesn't fit here: the Homebridge UI rewrites
  `config.json` whenever a setting changes.
- **On the volume** the data is stored unencrypted on the Mayastor disks, like
  every other app's volume. Anyone who can `kubectl exec` into the namespace
  can read it. The read-only claude-agent can't (it has no exec).
- **Logs:** Homebridge prints the setup code (PIN) and the setup link
  (`X-HM://...`) at every start. Alloy masks both, and Matter pairing codes,
  for the `homebridge` namespace before the logs reach Loki
  (`addons/logging/values.yaml`). `kubectl logs` and `/homebridge/homebridge.log`
  still show them. Once the bridge is paired, the code alone can't add a new
  controller.
- **UI on the node's address:** with the node's network, the UI also answers
  over plain HTTP on port 8581 of the node's own address, next to the HTTPS
  route. That is the same as the container did before. Closing it would need
  the Talos host firewall on all three nodes set to block by default, with
  rules for etcd, the API, kubelet, Mayastor and everything else, which is a
  large change for one port. Instead keep a strong UI password, and use the
  HTTPS address.

## Trying again after a failed start

If the pod started but Homebridge did not work, go back to the container first
(next section), so the accessories work meanwhile. For the next try:

1. Check that the pod is waiting again (`Init:0/1`, as in step 1).
2. Do steps 3 to 6 again. Step 4 makes a fresh copy from container 105 (it may
   have changed since the first copy) and overwrites the file on the Mac; step
   5 switches the container off again; step 6 empties the volume before it
   copies, so nothing that the failed start wrote is kept.

## Going back to the container

Stop the pod first, so the two never run together:

```sh
POD=$(kubectl -n homebridge get pod -l app.kubernetes.io/name=homebridge -o name)
kubectl -n homebridge exec $POD -c homebridge -- rm /homebridge/.migrated
kubectl -n homebridge delete $POD     # the new pod waits again
```

Then on hp-gpu: `pct start 105 && pct exec 105 -- systemctl enable --now homebridge`
(and `pct set 105 --onboot 1`). Check that `kubectl -n homebridge get pods`
shows `Init:0/1` first.
