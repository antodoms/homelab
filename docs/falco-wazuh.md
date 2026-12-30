# Falco events in Wazuh

Falco (DaemonSet, `falco` namespace) sends every event of priority Notice or
higher to Falcosidekick, which forwards it three ways:

| Output       | Min. priority | Where to look                                   |
|--------------|---------------|-------------------------------------------------|
| Loki         | Notice        | Grafana Explore, `{namespace="falco"}`          |
| Wazuh syslog | Notice        | Wazuh dashboard / Grafana "Wazuh" datasource, `rule.groups:falco` |
| Alertmanager | Warning       | Telegram, Error and above only (kube-prometheus-stack routes) |

## How Wazuh reads them

Falcosidekick writes syslog over TCP with Go's `log/syslog`, so the manager's
syslog listener (`wazuh-manager-syslog:514`) receives lines like

```
2026-12-30T21:00:00Z falcosidekick-<pod> Falco[1]: {"output":"...","priority":"Notice","rule":"...","source":"syscall","hostname":"talos-worker-06",...}
```

Wazuh's pre-decoder does not understand the `Z` form of that timestamp, so the
stock `json` decoder (which needs the log to start with `{`) never fired and
no Falco event ever became an alert, although remoted received all of them.
The local decoder `falco` in `addons/wazuh/values.yaml` matches the header and
passes the JSON to Wazuh's JSON plugin. Local rules:

| Rule   | Level | When                                   |
|--------|-------|----------------------------------------|
| 100100 | 3     | any Falco event (`decoded_as falco`)   |
| 100101 | 6     | priority Notice                        |
| 100102 | 9     | priority Warning                       |
| 100103 | 12    | priority Error                         |
| 100104 | 15    | priority Critical                      |
| 100130 | 0     | Informational / Debug (dropped)        |

## Noise exceptions (Falco side)

`Contact K8S API Server From Container` fired ~12,900 times a day, almost all
from controllers that exist to talk to the API server. `addons/falco/values.yaml`
excepts ArgoCD, Mayastor call-home / diskpool operator, cert-manager and the
kube-prometheus-stack cert hook, each only when namespace, image and binary all
match. `claude-agent` is deliberately not excepted, so its kubectl calls stay in
the audit trail.

## Test it

This triggers the enabled rule `Terminal shell in container` (Notice) and
changes nothing: a throwaway busybox pod with an interactive shell, deleted on
exit.

```sh
kubectl run falco-test --rm -it --restart=Never --image=busybox:1.36 -- sh -c 'sleep 2'
```

Within a minute:

- Loki / Grafana Explore: `{namespace="falco"} |= "Terminal shell in container"`
- Wazuh: Grafana → Explore → Wazuh datasource, query `rule.id:100101 AND data.rule:"Terminal shell in container"`
  (or the Wazuh dashboard, Threat Hunting, filter `rule.groups: falco`)

`Read sensitive file untrusted` (e.g. `cat /etc/shadow`) is disabled in
`customRules`, so it is not a valid test.

## Debug

```sh
# Is the manager writing alerts at all? (last Falco alert, one line)
kubectl -n wazuh exec wazuh-manager-master-0 -c wazuh-manager -- sh -c 'grep "\"falco\"" /var/ossec/logs/alerts/alerts.json | tail -n 1 | cut -c1-300'

# Decode one line by hand (paste a line in the format above, Ctrl-D to end)
kubectl -n wazuh exec -it wazuh-manager-master-0 -c wazuh-manager -- /var/ossec/bin/wazuh-logtest
```

Phase 2 of logtest should show `name: 'falco'` and Phase 3 `id: '1001xx'`.
