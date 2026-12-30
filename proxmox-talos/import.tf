# Temporary import blocks - remove after successful apply

import {
  to = kubernetes_namespace_v1.media-center-operator
  id = "media-server-operator"
}

import {
  to = kubernetes_secret_v1.prowlarr_secrets[0]
  id = "media-server-operator/prowlarr-secrets"
}

import {
  to = kubernetes_secret_v1.mediafusion_secrets[0]
  id = "media-server-operator/mediafusion-secrets"
}

# Proxmox VM import blocks removed: all VMs are in state, and their module
# addresses are now keyed by hostname (see moved.tf).
