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
- **Plugins:** the image runs `npm install` from `/homebridge/package.json` at
  every start, so `node_modules` does not need to be copied.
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

3. Still on hp-gpu: stop Homebridge in the container, copy the data, and keep
   the container off. From here until step 5 HomeKit accessories show "No
   Response"; that is expected.

   ```sh
   pct exec 105 -- systemctl disable --now homebridge
   pct exec 105 -- tar czf - -C /var/lib/homebridge --exclude=./node_modules . > /root/homebridge-105.tgz
   ls -lh /root/homebridge-105.tgz
   pct shutdown 105
   pct set 105 --onboot 0
   ```

4. On the Mac, fetch the copy (keep it as the backup):

   ```sh
   mkdir -p ~/homelab-backups
   scp root@<hp-gpu>:/root/homebridge-105.tgz ~/homelab-backups/
   ```

5. Copy it into the waiting pod and let it start:

   ```sh
   POD=$(kubectl -n homebridge get pod -l app.kubernetes.io/name=homebridge -o name)
   kubectl -n homebridge exec -i $POD -c wait-for-migration -- tar xzf - -C /homebridge < ~/homelab-backups/homebridge-105.tgz
   kubectl -n homebridge exec $POD -c wait-for-migration -- sh -c 'ls -la /homebridge && touch /homebridge/.migrated'
   kubectl -n homebridge logs -f $POD -c homebridge
   ```

   The first start reinstalls the plugins (a few minutes). Done when the log
   says Homebridge is running and the accessories respond in the Home app.

6. If `config.json` pins a network interface (`"bind"` in `bridge`, or an
   `mdns` interface) from the container, such as `eth0`, remove it in the UI:
   the Talos nodes' interfaces have other names.

Container 105 stays on hp-gpu, switched off, until it is deleted in a separate
step.

## Going back to the container

Stop the pod first, so the two never run together:

```sh
POD=$(kubectl -n homebridge get pod -l app.kubernetes.io/name=homebridge -o name)
kubectl -n homebridge exec $POD -c homebridge -- rm /homebridge/.migrated
kubectl -n homebridge delete $POD     # the new pod waits again
```

Then on hp-gpu: `pct start 105 && pct exec 105 -- systemctl enable --now homebridge`
(and `pct set 105 --onboot 1`).
