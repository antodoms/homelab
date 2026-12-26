locals {
  cluster_name = var.account
  common_machine_config = {
    machine = {
      kubelet = {
        # Below config is required by TalosCCM but we are not using TalosCCM cause it was causing the bootstrap to fail
        # extraArgs = {
        #   cloud-provider = "external"
        #   rotate-server-certificates = true
        # }
      }
      features = {
        rbac = true
        stableHostname = true
        apidCheckExtKeyUsage = true
        diskQuotaSupport = true
        kubePrism = {
          enabled = true
          port    = 7445
        }
        hostDNS = {
          enabled = true
          resolveMemberNames = true
          forwardKubeDNSToHost = true
        }
      }
      network = {
        kubespan = {
          enabled: true
        }
      }
      registries = {
        config = {
          "registry.${local.ingress_domain}" = {
            tls = {
              insecureSkipVerify = true
            }
          }
          "docker-registry.docker-registry.svc.cluster.local:5000" = {
            tls = {
              insecureSkipVerify = true
            }
          }
        }
      }
    }

    cluster = {
      # see https://www.talos.dev/v1.7/talos-guides/discovery/
      # see https://www.talos.dev/v1.7/reference/configuration/#clusterdiscoveryconfig
      discovery = {
        enabled = true
      }
    }
  }
}
locals {
  # Mayastor io-engine requirements: 2MiB hugepages (2GiB total), the engine
  # label the DaemonSet selects on, and the host paths it bind-mounts.
  # Applied to every worker and to control plane nodes with "storage": true.
  storage_node_machine_config = {
    machine = {
      sysctls = {
        "vm.nr_hugepages" = "1024"
      }
      nodeLabels = {
        "openebs.io/engine" = "mayastor"
      }
      kubelet = {
        extraMounts = [
          {
            destination = "/var/openebs"
            type        = "bind"
            source      = "/var/openebs"
            options     = ["bind", "rshared", "rw"]
          },
          {
            destination = "/var/local"
            type        = "bind"
            source      = "/var/local"
            options     = ["bind", "rshared", "rw"]
          }
        ]
      }
    }
  }
}
