# Descheduler: spreading pods out again

Kubernetes places a pod once and never moves it. When a server is turned off,
its pods are restarted on the other two, and they stay there after it comes
back. [Descheduler](https://github.com/kubernetes-sigs/descheduler)
(Kubernetes SIG Scheduling) fixes that: every 10 minutes it evicts a few pods
from nodes that are busier than average, and the normal scheduler puts them
back on the emptiest node that fits.

Addon: `addons/descheduler` (ArgoCD app `descheduler`, namespace `descheduler`).

## How it decides

- **What "busy" means:** resource *requests* and pod count, as a percent of each
  node's own size, compared with the cluster average (`useDeviationThresholds`).
  A node more than 10 points above the average on CPU, memory or pods gives pods
  to nodes more than 10 points below on all three. Requests, not live usage,
  because that is what the scheduler uses: balancing on usage would let the
  scheduler place an evicted pod right back.
- **Requests matter.** A pod without requests looks free to both the scheduler
  and the descheduler, so the big ones (Prometheus, ArgoCD application
  controller, Alloy) now have requests sized from their 7-day peak use.
- **Also:** spreads replicas of one Deployment over nodes (`RemoveDuplicates`),
  fixes broken topology spread constraints, and moves pods whose required node
  affinity no longer matches.

## What it never touches

- Pods with a PersistentVolumeClaim (Mayastor and hostpath volumes: databases,
  Prometheus, Loki, media app configs). They also stay put while volumes rebuild
  after a node returns.
- DaemonSets, system-critical pods, and these namespaces: kube-system, openebs,
  llama-cpp (pinned to the GPU on talos-worker-02), wazuh, logging,
  envoy-gateway-system, ingress-nginx, metallb-system.
- For balancing (`LowNodeUtilization`) also the critical apps, which may not
  run on `talos-worker-00` ([critical-apps.md](critical-apps.md)). They are
  still spread over the two Z440s by `RemoveDuplicates`, and moved off
  `talos-worker-00` by `RemovePodsViolatingNodeAffinity` if one lands there.
- Pods younger than 1 hour, so nothing bounces between nodes.
- At most 5 pods per run (3 per node, 2 per namespace). After a node comes back
  it fills up over roughly an hour.

An evicted single-replica app restarts on another node: a few seconds to a
minute of downtime for that app. PodDisruptionBudgets are respected.

## Checking it

```sh
kubectl -n descheduler logs deploy/descheduler | grep -iE "evicted|underutilized|overutilized"
kubectl get events -A --field-selector reason=Descheduled
```

To turn it off, set `descheduler.enable: false` in `chart/values.yaml`.

Upgrades: the descheduler's minor version follows Kubernetes (0.32 for 1.32).
Renovate is held below 0.33; raise that cap in `renovate.json5` and bump
`addons/descheduler/Chart.yaml` when Kubernetes is upgraded.
