# Plex in the cluster

Plex runs in the `media-server-operator` namespace (`addons/media-server-operator`,
`plex.*` values). Media stays on the ASUSTOR NAS over NFS; only Plex's own
database and metadata live in the cluster.

| What | Where |
| --- | --- |
| Config / database (`/config`) | PVC `pvc-plex-config`, 30Gi, `mayastor-sc` (SQLite must not sit on NFS) |
| Movies / TV (`/movies`, `/tv`) | The media NFS share on the NAS (`media/movies`, `media/tv`) |
| Extra NAS folders | `plex.extraNfsMounts` (read-only NFS mounts) |
| Transcode scratch (`/transcode`) | `emptyDir`, 20Gi |
| Apps / LAN clients | `http://<plex-lb-ip>:32400` (MetalLB, `plex-lb`) |
| Browser | `https://plex.homelab.home` (Envoy Gateway HTTPRoute) |

There is no GPU in the cluster, so transcoding uses the CPU. Direct play is
what works well; one 1080p transcode at a time is about the limit of a 4-vCPU
worker.

## First start: claim the server

Plex only lets you claim an unclaimed server from its "local" network, and
claim tokens expire in 4 minutes, so do it through a port-forward:

```sh
kubectl -n media-server-operator port-forward deploy/plex 32400:32400
# open http://localhost:32400/web and sign in; the server is claimed to your account
```

Then in Settings:

- **Network → LAN Networks**: your home and cluster subnets, comma-separated
  (so clients on other subnets count as local and are not bandwidth-limited).
- **Network → Custom server access URLs**: `http://<plex-lb-ip>:32400`.
- **Transcoder → Transcoder temporary directory**: `/transcode`.
- **Remote Access** (optional): forward TCP 32400 on the router to
  `<plex-lb-ip>:32400` and set the manual public port to 32400.

Find `<plex-lb-ip>` with
`kubectl -n media-server-operator get svc plex-lb`. To pin it, set
`plex.service.loadBalancerIP` in the encrypted SOPS values, not in git.

## Moving the old NAS Plex over (keeps watch history)

Only needed if you want the old library, watch history and metadata instead
of starting fresh.

1. On the NAS, stop the Plex app. Find its data folder: the one containing
   `Plug-in Support/Databases/com.plexapp.plugins.library.db` (on ASUSTOR it
   is usually in the Plex share, named `Plex Media Server`).
   Note the media folder paths the old libraries use.
2. Add those media folders to `plex.extraNfsMounts` (make sure the NAS NFS
   export allows the cluster subnet), merge, and let ArgoCD sync.
3. Copy the data folder into the PVC with Plex stopped:

   ```sh
   kubectl -n media-server-operator scale deploy/plex --replicas=0
   # tar the "Plex Media Server" folder on the NAS (skip Cache/ and Codecs/), then
   # run a temporary pod that mounts pvc-plex-config and untar it to
   # /config/Library/Application Support/Plex Media Server
   kubectl -n media-server-operator scale deploy/plex --replicas=1
   ```

   Files must be owned by UID 1002 / GID 1000 (`general.puid`/`pgid`).
4. In each library, add the new in-pod path (e.g. `/nas/movies`), scan, then
   remove the old NAS path. Items that match keep their watch state.
5. Keep the NAS Plex app off afterwards, or both servers will show up in apps.
