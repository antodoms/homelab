
locals {
  media_server_enabled = yamldecode(file("${path.module}/../chart/values.yaml"))["mediaServerOperator"]["enable"]
}

resource "random_password" "mediafusion_secret" {
  length  = 16
  special = false
}

resource "random_password" "prowlarr_api_key" {
  length  = 32
  special = false
}

resource "kubernetes_namespace_v1" "media-center-operator" {
  metadata {
    name = "media-server-operator"
  }

  depends_on = [
    talos_machine_bootstrap.this,
    talos_cluster_kubeconfig.this
  ]
}

resource "kubernetes_secret_v1" "prowlarr_secrets" {
  count = local.media_server_enabled ? 1 : 0
  metadata {
    name      = "prowlarr-secrets"
    namespace = "media-server-operator"
  }

  data = {
    PROWLARR_API_KEY = random_password.prowlarr_api_key.result
  }

  type = "generic"

  depends_on = [kubernetes_namespace_v1.media-center-operator]
}

resource "kubernetes_secret_v1" "mediafusion_secrets" {
  count = local.media_server_enabled ? 1 : 0
  metadata {
    name      = "mediafusion-secrets"
    namespace = "media-server-operator"
  }

  data = {
    SECRET_KEY = random_password.mediafusion_secret.result
  }

  type = "generic"

  depends_on = [kubernetes_namespace_v1.media-center-operator]
}

# API keys for Sonarr, Radarr and SABnzbd. Generated once and kept in the
# Terraform state, so they survive pod restarts, volume loss and a cluster
# rebuild. The apps load them at start-up (Sonarr/Radarr via
# *__AUTH__APIKEY env, SABnzbd via its init container) and Configarr uses
# them to link everything together. See docs/media-server-config.md.
resource "random_password" "arr_api_keys" {
  for_each = toset(["sonarr", "radarr", "sabnzbd"])
  length   = 32
  special  = false
  upper    = false
}

resource "kubernetes_secret_v1" "arr_api_keys" {
  count = local.media_server_enabled ? 1 : 0
  metadata {
    name      = "arr-api-keys"
    namespace = "media-server-operator"
  }

  data = {
    SONARR_API_KEY  = random_password.arr_api_keys["sonarr"].result
    RADARR_API_KEY  = random_password.arr_api_keys["radarr"].result
    SABNZBD_API_KEY = random_password.arr_api_keys["sabnzbd"].result
  }

  type = "generic"

  depends_on = [kubernetes_namespace_v1.media-center-operator]
}
