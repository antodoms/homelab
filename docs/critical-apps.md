# Critical apps stay off hp-gpu

hp-gpu (the ML350, VM 300, `talos-worker-00`) is loud and gets switched off.
When it was off from 2026-12-31 to 2027-01-02, Prometheus and Loki were on it
and hung in `Terminating`, so there were no metrics, logs or metric alerts for
a day. So the apps the house and the cluster depend on never run there: they
run on the two Z440s, `talos-worker-02` (hp-z-server-a) and `talos-worker-06`
(hp-z-server-b). hp-gpu stays in the cluster for the third etcd and Mayastor
etcd member, the third copy of every volume, and everything that can wait.

## The rule

- Terraform gives `talos-worker-00` the node label
  `homelab/critical-apps=avoid` (`node_labels` in `config/vars/homelab.json`,
  applied by `make apply` as a Talos machine config change, no reboot).
- Every critical pod has a required node affinity
  `homelab/critical-apps NotIn [avoid]`. A node without the label counts as
  allowed, so the rule does nothing until the label is there, and a new or
  replacement server takes critical apps unless it is given the label too.
- To let hp-gpu (or a server that replaces it) take critical apps again, drop
  its `node_labels` and run `make apply`.

## What counts as critical

| Area | Apps (namespace) | Where the rule is set |
|---|---|---|
| Home network | AdGuard DNS (`adguard`), UniFi controller + its MongoDB (`unifi`), Homebridge (`homebridge`) | each addon's `values.yaml` (`affinity`) |
| Front door | Envoy Gateway controller and Envoy proxies (`envoy-gateway-system`) | `addons/envoy-gateway/values.yaml`, `templates/envoyproxy.yaml` |
| GitOps | all of Argo CD (`argocd`) | `addons/argocd/values.yaml` (`global.affinity`) |
| Certificates | cert-manager controller, webhook, cainjector (`cert-manager`) | `addons/cert-manager/values.yaml` |
| Metrics and alerts | Prometheus, Alertmanager, Grafana, operator, kube-state-metrics (`kube-prometheus-stack`) | `addons/kube-prometheus-stack/values.yaml` |
| Logs | Loki, Alloy (`logging`) | `addons/logging/values.yaml` |
| Security | Wazuh manager, indexer, dashboard (`wazuh`), Falcosidekick (`falco`) | `addons/wazuh/values.yaml`, `addons/falco/values.yaml` |
| Remote help | claude-agent (`claude-agent`), for cluster questions while away | `addons/claude-agent/values.yaml` |

Kept off hp-gpu too, though not critical: LibreChat's vector database (a
CloudNativePG primary and standby, one on each Z440, `addons/librechat`).
Its pods have volumes, so the descheduler never moves them.

Not critical, free to use hp-gpu: media apps, LibreChat and its sandbox,
HolmesGPT, CloudNativePG and OpenTelemetry operators, VPA, metrics-server,
Reloader, the descheduler, argocd-image-updater, trust-manager.
llama.cpp is pinned to the RX 470 on `talos-worker-02` anyway.

Not covered, on purpose:

- DaemonSets (Mayastor io-engine and CSI node, node-exporter, Falco, MetalLB
  speakers, ...) run on every node by design.
- Kubernetes etcd and Mayastor etcd need all three members.
- The Mayastor control plane (agent-core, api-rest, CSI controller, diskpool
  operator) and the MetalLB controller: their charts only take a
  `nodeSelector`, which Mayastor also applies to its DaemonSets. They are
  Deployments, so when their node dies Kubernetes starts them elsewhere after
  about 5 minutes.

## The descheduler agrees

- `RemovePodsViolatingNodeAffinity` moves critical pods without a volume off
  `talos-worker-00` within about 10 minutes of the label appearing.
- Pods with a volume are never evicted (`ignorePvcPods`): move those by hand,
  below.
- `LowNodeUtilization` leaves the critical namespaces alone. hp-gpu will often
  be the emptiest node, and that plugin does not check that an evicted pod can
  land there, so critical pods would be evicted over and over only to land on
  the other Z440. Non-critical pods still move to hp-gpu as before.

## Moving the critical pods that have volumes

Only when every Mayastor volume is Online, and one pod at a time:

```sh
kubectl get pods -A -o wide --field-selector spec.nodeName=talos-worker-00 \
  | grep -E '^(adguard|argocd|cert-manager|claude-agent|envoy-gateway-system|falco|homebridge|kube-prometheus-stack|logging|unifi|wazuh) '
kubectl -n <namespace> delete pod <pod>   # comes back on a Z440
kubectl -n <namespace> get pods -o wide -w
```

The volume's data does not move (Mayastor keeps its three copies where they
are); only the pod and its NVMe-oF target do.

## Room on two servers

Both Z440s have 128 GB. Their VMs have 72 GB (worker-02, also the GPU pod) and
48 GB (worker-06). All pod requests in the cluster add up to about 40 GiB, the
critical ones to well under half of that, so either Z440 can carry every
critical app for a while if the other one is down.

## When a server is off

- hp-gpu off: nothing critical stops. Volumes run on two of three copies.
  Creating a **new** 3-copy volume (`mayastor-sc`) waits until hp-gpu is back;
  `mayastor-sc-2repl` works.
- A Z440 off: its critical StatefulSets (Prometheus, Loki, Wazuh, UniFi, ...)
  hang in `Terminating`, because Kubernetes can't tell a dead node from a
  cut-off one. If the server is really off and stays off, tell Kubernetes so;
  the pods then start on the other Z440:

  ```sh
  kubectl taint nodes <node> node.kubernetes.io/out-of-service=nodeshutdown:NoExecute
  # once the node is back and Ready:
  kubectl taint nodes <node> node.kubernetes.io/out-of-service-
  ```

## Adding a critical app

Give its pods the same affinity (copy it from any values file above), add its
namespace to the list here and to the critical-apps list under
`LowNodeUtilization` in `addons/descheduler/values.yaml`.
