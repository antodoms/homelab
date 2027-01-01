data "talos_machine_configuration" "controller" {
  for_each = { for n in local.master_nodes : n.hostname => n }
  cluster_name     = local.cluster_name
  cluster_endpoint = local.cluster_endpoint
  machine_secrets  = talos_machine_secrets.this.machine_secrets
  machine_type     = "controlplane"
  talos_version = local.talos_version
  kubernetes_version = local.kubernetes_version
  examples           = false
  docs               = false
  config_patches = concat([
    yamlencode(local.common_machine_config),
    yamlencode({
      machine = {
        certSANs = [
          local.cluster_vip,
          each.value.address,
          "localhost"
        ]
        install = {
          disk = "/dev/sda"
        }
        network = {
          hostname = each.value.hostname
          nameservers = [
            local.gateway_ip
          ]
          interfaces = [
            {
              interface = "eth0"
              dhcp      = false
              addresses = [
                "${each.value.address}/24"
              ]
              vip = {
                ip = local.cluster_vip
              }
            }
          ]
        }
        features = {
          kubernetesTalosAPIAccess = {
            enabled = true
            allowedRoles = [ "os:reader"]
            allowedKubernetesNamespaces = [ "talos-ccm", "kube-system" ]
          }
        }
      }
      cluster = {
        # allow regular workloads to be scheduled on control plane nodes
        allowSchedulingOnControlPlanes = true
      }
    }),
    yamlencode({
      cluster = {
        inlineManifests = [
          {
            name = "argocd"
            contents = join("---\n", [
              yamlencode({
                apiVersion = "v1"
                kind       = "Namespace"
                metadata = {
                  name = local.argocd_namespace
                }
              }),
              data.helm_template.argocd.manifest,
              "# Source argocd.tf\n${local.argocd_manifest}",
            ])
          }
        ]
      }
    })
  ],
  # Control plane nodes that also carry Mayastor storage and LoadBalancer
  # traffic (workers promoted to control plane; see docs/talos-consolidation.md).
  try(each.value.storage, false) ? [
    yamlencode(local.storage_node_machine_config),
    yamlencode({
      machine = {
        nodeLabels = {
          # Talos labels control plane nodes as excluded from external load
          # balancers. Storage nodes must announce LB IPs and run Envoy.
          "node.kubernetes.io/exclude-from-external-load-balancers" = {
            "$patch" = "delete"
          }
        }
        kubelet = {
          extraConfig = {
            # keep headroom for etcd, apiserver and the io-engine
            systemReserved = {
              cpu    = "500m"
              memory = "1Gi"
            }
            kubeReserved = {
              cpu    = "500m"
              memory = "2Gi"
            }
          }
        }
      }
    }),
  ] : [
    yamlencode({
      machine = {
        nodeLabels = {
          # Set explicitly (Talos default) so Cilium L2 and Envoy, which select
          # on this label, keep away from plain control plane nodes.
          "node.kubernetes.io/exclude-from-external-load-balancers" = ""
        }
      }
    }),
  ],
  # Extra Kubernetes node labels from config/vars/<account>.json
  # ("node_labels"), e.g. homelab/critical-apps=avoid on talos-worker-00 keeps
  # critical apps off hp-gpu (docs/critical-apps.md).
  length(try(each.value.node_labels, {})) > 0 ? [
    yamlencode({
      machine = {
        nodeLabels = each.value.node_labels
      }
    }),
  ] : [])
}
