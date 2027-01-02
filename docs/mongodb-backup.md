# MongoDB backups to the NAS

LibreChat (users, chats), UniFi (access points, settings) and MediaFusion
each run a single MongoDB on the servers' own disks (Mayastor). Mayastor keeps
copies on several nodes, which covers a dead disk or server, but not a bad
upgrade, an accidental delete or a corrupt database: those are copied to
every replica at once. The nightly dumps here cover that.

The live data stays on the servers. The NAS only holds the dumps.

## What runs

ArgoCD app `mongodb-backup` (`addons/mongodb-backup`), namespace
`mongodb-backup`, one CronJob per database (Melbourne time):

| CronJob | Time | Database |
|---------|------|----------|
| `mongodb-backup-librechat` | 02:30 | `librechat-mongodb.librechat` (user `librechat`) |
| `mongodb-backup-unifi` | 02:40 | `unifi-mongodb.unifi` (user `root`) |
| `mongodb-backup-mediafusion` | 02:50 | `mediafusion-mongodb-svc.media-server-operator` (no login) |

Each run writes one gzipped `mongodump --archive` of the whole server to

```
<NAS>:/volume1/k8s-backups/mongodb/<name>/<name>-YYYYMMDD-HHMM.archive.gz
```

It writes to a hidden `.part` file first and renames it only when the dump
finished and isn't empty, then deletes dumps older than 14 days
(`keepDays`). A failed night deletes nothing.

Passwords are the apps' own, read from the SOPS file by helm-secrets
(`librechat.secrets.mongoPassword`, `unifi.secrets.mongoRootPassword`). The
NAS address is the bootstrap `NfsServerIp` (SOPS `network.nfs_server`); no
address is in Git.

Alerts (Telegram): `KubeJobFailed` when a run fails, and `MongoBackupTooOld`
when a CronJob has had no good run for 36 hours.

## One-time NAS setup

The jobs fail (and alert) until this folder exists.

1. ASUSTOR ADM, **Access Control > Shared Folders > Add**: name
   `k8s-backups` on Volume 1. Give **no** SMB/AFP access to other users
   (Access rights: Deny for everyone except admin). The LibreChat dumps hold
   private chats.
2. **Services > NFS**: make sure NFS is on. Then on the `k8s-backups` folder,
   **NFS Privileges > Add**: the same rule as the Plex share the media apps
   use (same client addresses, Read & Write, same root/user mapping). List
   the three Talos node addresses rather than the whole home network, so
   other devices at home can't mount it.
3. Start a run now instead of waiting for the night, and watch it:

   ```sh
   kubectl -n mongodb-backup create job --from=cronjob/mongodb-backup-librechat test-librechat
   kubectl -n mongodb-backup logs -f job/test-librechat
   kubectl -n mongodb-backup delete job test-librechat
   ```

   The log ends with a listing of the folder. `Permission denied` on
   `mkdir` means the NFS rule maps the job's user (uid 1002, gid 1000,
   `runAsUser`/`runAsGroup`) to someone who can't write there: fix the
   mapping, or change the two values to a user that can.

## Restore

Restore into the running database of the same app. `--drop` replaces each
collection with the dumped one, so stop the app first (not the database).
ArgoCD's self-heal would start it again within seconds, so pause that app's
auto-sync first (the next sync of `bootstrap-addons` turns it back on):

```sh
# 1. Pause auto-sync, stop the app, keep Mongo running.
#    librechat: deploy/librechat   unifi: statefulset/unifi
#    mediafusion (app media-server-operator): deploy/mediafusion and deploy/dramatiq-worker
kubectl -n argocd patch app librechat --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
kubectl -n librechat scale deploy/librechat --replicas=0

# 2. Run mongorestore from the NAS copy, in the backup namespace.
kubectl -n mongodb-backup run restore --rm -it --restart=Never \
  --image=mongo:8.0.40 \
  --overrides='{"spec":{"securityContext":{"runAsUser":1002,"runAsGroup":1000},
    "containers":[{"name":"restore","image":"mongo:8.0.40","stdin":true,"tty":true,
      "command":["bash"],
      "env":[{"name":"MONGO_URI","valueFrom":{"secretKeyRef":{"name":"mongodb-backup","key":"librechat"}}}],
      "volumeMounts":[{"name":"b","mountPath":"/backup","readOnly":true}]}],
    "volumes":[{"name":"b","nfs":{"server":"<NAS>","path":"/volume1/k8s-backups"}}]}}'
# inside the pod:
ls -lh /backup/mongodb/librechat/
mongorestore --uri="$MONGO_URI" --gzip --archive=/backup/mongodb/librechat/<file>.archive.gz --drop

# 3. Start the app again and turn auto-sync back on.
kubectl -n librechat scale deploy/librechat --replicas=1
kubectl -n argocd patch app librechat --type merge \
  -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
```

For UniFi use key `unifi`, for MediaFusion key `mediafusion`. Replace `<NAS>`
with the value of `network.nfs_server` from `sops -d config/secrets/homelab.enc.yaml`.

The dumps skip nothing the app needs: the root users see every database,
including UniFi's `unifi_stat`. To restore only one database, add
`--nsInclude='<db>.*'`.

## Sizes and the NAS

LibreChat and UniFi dumps are small (MBs). MediaFusion's can be larger (its
volume is 5 Gi); 14 of them still fit easily. The NAS only receives one
compressed stream a night, which its 1 GB of RAM handles fine.
