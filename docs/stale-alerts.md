# Alerts that stay firing after the cause is gone

Some alerts keep firing because an old object is left behind, not because
anything is wrong now. These are the known cases and how to clear them.
All commands are run from a machine with cluster access.

## Leftover objects from old chart versions (KubeProxyDown)

Argo CD 3 tracks the objects it owns by annotation. Objects created by much
older chart versions carry only the old `argocd.argoproj.io/instance` label,
so Argo CD doesn't see them as part of the app and `prune: true` never
removes them. In January 2027 this left the kube-proxy PrometheusRule from
kube-prometheus-stack 58.2.1 in place after `kubeProxy.enabled: false`
(its `absent(up{job="kube-proxy"})` then fires forever as KubeProxyDown).
kube-proxy itself runs fine; only its metrics are off (Talos binds them to
localhost).

List objects of the monitoring release that a current chart didn't make:

```sh
kubectl get prometheusrule,servicemonitor,podmonitor,configmap,service -A \
  -l release=kube-prometheus-stack,chart,'chart!=kube-prometheus-stack-84.4.0' \
  -L chart
```

(Change `84.4.0` to the version in `addons/kube-prometheus-stack/Chart.yaml`.)
Check that each one listed is not in the Argo CD app's resource list, then
delete it by name.

## Completed pods left after a server shutdown (KubeHpaMaxedOut)

When a node shuts down gracefully, its pods end as `Completed` or `Error`
and stay until deleted. An HPA appears to count leftover `Completed` pods of its
Deployment as busy when scaling down, so it stays up (Argo CD's repo-server sat at
3 of 3 replicas with ~1% CPU and 21% memory). After a server has been off,
list the leftovers:

```sh
kubectl get pods -A --field-selector=status.phase=Succeeded \
  -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,OWNER:.metadata.ownerReferences[0].kind
```

Rows whose owner is `ReplicaSet`, `StatefulSet` or `DaemonSet` are leftovers:
delete them with `kubectl -n <namespace> delete pod <name>`. Rows owned by
`Job` are normal finished runs. For Argo CD's repo-server alone:

```sh
kubectl -n argocd delete pod -l app.kubernetes.io/name=argocd-repo-server \
  --field-selector=status.phase=Succeeded
```

## A failed Job run (KubeJobFailed)

KubeJobFailed fires while a failed Job object exists, even when later runs
work. Configarr's CronJob removes finished runs after a day
(`ttlSecondsAfterFinished`), so a one-off failure clears itself. To clear
one sooner: `kubectl -n <namespace> delete job <name>`.

## CPUThrottlingHigh on io-engine

Mayastor's io-engine busy-polls its 2 CPUs (SPDK), so it is always at its
CPU limit. The CPUThrottlingHigh rule in
`addons/kube-prometheus-stack/values.yaml` skips container `io-engine`.
It is an info alert and never goes to Telegram.
