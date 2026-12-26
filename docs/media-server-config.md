# Media server config from Git

What brings the media apps (`addons/media-server-operator`) back if their
volumes, or the whole cluster, are lost.

## What comes back from where

| App | From Git | From the NAS | Lost |
|---|---|---|---|
| Sonarr | API key, URL base, root folder, download clients, Prowlarr link (so indexers), backup policy | Daily backup zip: series list, quality profiles, history, everything else | Changes since the last backup |
| Radarr | API key, URL base, root folder, download clients, Prowlarr link | Its whole config folder (it lives on the NAS) | Nothing |
| Prowlarr | API key (Terraform, `prowlarr-secrets`), URL base | Its whole config folder (indexers etc.) | Nothing |
| SABnzbd | API key, folders, categories (initial `sabnzbd.ini`) | Its whole config folder | Nothing |
| Transmission | `settings.json` (initial) | Its whole config folder | Nothing |
| MediaFusion | All settings (env in `mediafusion-resources.yml`); `SECRET_KEY` (Terraform state) | | Scraped catalogue in MongoDB; it rebuilds by scraping again |

MediaFusion keeps no per-user settings on the server: they are encrypted
into each Stremio addon URL with `SECRET_KEY`
([docs](https://mhdzumair.github.io/MediaFusion/configuration/security/)).
As long as `SECRET_KEY` stays the same, every installed addon URL keeps
working. Terraform generates it (`random_password.mediafusion_secret`) and
keeps it in the S3 state, so `terraform apply` recreates the same Secret.

## How it works

- **API keys** are pinned from Git. Sonarr and Radarr read
  `SONARR__AUTH__APIKEY` / `RADARR__AUTH__APIKEY`, which override
  `config.xml`. SABnzbd's init container writes `api_key` into
  `sabnzbd.ini`. Prowlarr was already pinned by Terraform. The values live
  in SOPS under `arrApiKeys` in `config/secrets/homelab.enc.yaml`, rendered
  into the `arr-api-keys` Secret.
- **[Configarr](https://configarr.de)** (AGPL-3.0) runs hourly as the
  `configarr` CronJob and applies `configarr.config` from `values.yaml`
  through each app's API. It never deletes anything that isn't listed,
  except root folders (only `/tv` and `/movies` are kept).
- **Sonarr backups** go to `/backups`, which is
  `config/backups/sonarr` on the NAS share
  (`10.27.27.3:/volume1/Plex/Library/K8S`). Daily, kept 28 days.

## One-time setup

1. Copy the current keys, so nothing that already talks to these apps
   breaks:
   - Sonarr: Settings > General > API Key
   - Radarr: Settings > General > API Key
   - SABnzbd: Config > General > API Key
2. Add them to SOPS:
   ```sh
   sops config/secrets/homelab.enc.yaml
   ```
   ```yaml
   arrApiKeys:
     sonarr: <key>
     radarr: <key>
     sabnzbd: <key>
   ```
   Commit and push. ArgoCD creates `arr-api-keys` and the `configarr`
   CronJob, in dry-run mode.
3. Run it once and read what it would change:
   ```sh
   kubectl -n media-server-operator create job --from=cronjob/configarr configarr-manual
   kubectl -n media-server-operator logs -f job/configarr-manual
   ```
   If it wants to add a second download client or Prowlarr app, the names
   in Git don't match yours: rename them in `configarr.config` (or in the
   app) and run again. Same for categories (`tv_category`,
   `movie_category`).
4. When the diff is empty or only what you want, set
   `configarr.dryRun: false` in `addons/media-server-operator/values.yaml`.

## Restoring Sonarr after losing its volume

1. ArgoCD recreates the PVC and Sonarr starts empty, with the same API
   key. Within the hour Configarr re-adds the root folder, download
   clients and the Prowlarr link, and Prowlarr pushes the indexers back.
2. For the series list, profiles and history, open Sonarr > System >
   Backup > Restore Backup and pick the newest zip from
   `config/backups/sonarr` on the NAS (or upload it from your computer).
   Sonarr restarts with the restored database.

## Not covered yet

- Quality profiles and custom formats aren't in Git. Configarr can manage
  them (by hand or from TRaSH-Guides templates); add them to
  `configarr.config` once the ones in use are written down. Until then they
  come back from the Sonarr backup.
- Grafana dashboards made in the UI and AdGuard UI changes live only in
  `emptyDir`.
