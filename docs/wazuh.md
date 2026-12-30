# Wazuh passwords

Zoho SSO is how people sign in to the dashboard. Wazuh's parts still log in to
each other with built-in accounts, and until these are set in SOPS they use
the wazuh-helm chart's publicly known defaults:

| Account | Used by | SOPS keys (`config/secrets/homelab.enc.yaml`) |
|---|---|---|
| indexer `admin` | manager's filebeat (log shipping); break-glass dashboard login | `wazuh.indexer.cred.password`, `wazuh.indexer.cred.passwordHash` |
| indexer `kibanaserver` | the dashboard's own connection to the indexer | `wazuh.dashboard.cred.password`, `wazuh.dashboard.cred.passwordHash` |
| manager API `wazuh-wui` | the dashboard's Wazuh app | `wazuh.wazuh.apiCred.password` |
| authd enrolment password | agent registration (no agents run today) | `wazuh.wazuh.authd.pass` |
| indexer `grafana` (read-only) | Grafana's "Wazuh" datasource | `wazuh.indexer.grafanaReader.passwordHash`, `kube-prometheus-stack.grafana.envRenderSecret.WAZUH_INDEXER_GRAFANA_PASSWORD` |

SSO users don't have internal passwords, so none of this changes how you sign in.

## Set or rotate them

From `proxmox-talos` on a machine with the SOPS keys:

```sh
git pull
make wazuh-passwords          # first time; refuses if any key is already set
make wazuh-passwords FORCE=1  # later rotations: replaces all of them
git diff --stat               # only config/secrets/homelab.enc.yaml changes
git add ../config/secrets/homelab.enc.yaml
git commit -m "rotate wazuh passwords" && git push
```

The script (`scripts/wazuh/set-passwords.sh`) makes random 32-character
passwords, bcrypt hashes (cost 12, via `htpasswd` or python `bcrypt`) and
writes them with `sops set`, which needs sops 3.9 or later (`brew upgrade sops`; the script checks). It works from any folder and prints no values.

## What happens on the next ArgoCD sync

1. The `indexer-cred`, `dashboard-cred`, `wazuh-api-cred` and `wazuh-authd-pass`
   Secrets and the indexer ConfigMap (with the new hashes) are applied.
2. The securityadmin Job (a Sync hook) loads the new hashes into the security
   index. From then on the old passwords stop working.
3. The chart's `autoreload` checksums (pod-template annotations of the rendered
   Secrets and ConfigMaps) changed, so in the same sync the manager restarts
   (filebeat gets the new `admin` password; the entrypoint resets the `wazuh-wui`
   API password), the dashboard restarts (new `kibanaserver` and API logins) and
   the indexer restarts (its ConfigMap holds the hashes). Grafana restarts because
   its env secret changed, and its datasource can now log in.

Steps 2 and 3 run side by side; there is no way to order them without sync
waves, which deadlock this app (the hook would wait on a dashboard that can't
become healthy). So for a few minutes you may see 401s, a red dashboard and the
securityadmin Job retrying while the indexer restarts. It settles once all
three are back. Filebeat keeps its place in `alerts.json` on the manager's
volume, so it catches up. Falco syslog sent while the manager restarts is lost.

Reloader is not used for passwords: the app ignores `/metadata/annotations`
(ignoreDifferences + RespectIgnoreDifferences), so ArgoCD never updates the
Reloader annotations on the live StatefulSet/Deployment, and editing them in Git
does nothing. Pod-template annotations are applied, which is why the checksums
work.

If a pod still runs on old credentials (for example after a manual Secret edit):

```sh
kubectl -n wazuh rollout restart statefulset/wazuh-manager-master deployment/wazuh-dashboard
```

## Check it

```sh
kubectl -n wazuh get pods                    # manager and dashboard restarted, Running
kubectl -n wazuh get job                     # securityadmin job Completed (or gone: HookSucceeded)
kubectl -n wazuh exec wazuh-manager-master-0 -c wazuh-manager -- filebeat test output
```

`filebeat test output` should end with `talk to server... OK`. Then sign in to
the dashboard with Zoho as usual, and in Grafana open Connections → Data
sources → Wazuh → Save & test.

Break-glass login (dashboard "Log in with username"): user `admin`, password from
`sops --decrypt --extract '["wazuh"]["indexer"]["cred"]["password"]' config/secrets/homelab.enc.yaml`.

## Way back

- Remove the keys from SOPS (`sops config/secrets/homelab.enc.yaml`, delete the
  `cred`, `apiCred`, `authd` and `grafanaReader` entries) and push: the chart
  defaults come back on the next sync, the same way.
- If the dashboard is locked out because the security index didn't get the new
  hashes (Job failed), run securityadmin by hand inside `wazuh-indexer-0`. The
  pod's own config files are subPath mounts and stay stale until it restarts,
  so delete the pod first (`kubectl -n wazuh delete pod wazuh-indexer-0`), wait
  for it to be Ready, then:

  ```sh
  kubectl -n wazuh exec wazuh-indexer-0 -c wazuh-indexer -- env JAVA_HOME=/usr/share/wazuh-indexer/jdk \
    sh /usr/share/wazuh-indexer/plugins/opensearch-security/tools/securityadmin.sh \
    -cd /usr/share/wazuh-indexer/config/opensearch-security/ -nhnv \
    -cacert certs/root-ca.pem -cert certs/admin.pem -key certs/admin-key.pem \
    -p 9200 -icl -h localhost
  ```

  It authenticates with the admin client certificate, not a password.
