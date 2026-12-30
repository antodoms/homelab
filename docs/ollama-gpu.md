# Ollama on the RX 470 (hp-z-server-a)

hp-z-server-a has a Sapphire RX 470 (Polaris 10, 8 GB). It is passed through
to talos-worker-02 (VM 302), and `addons/ollama` runs Ollama on it.

- ROCm no longer supports Polaris (gfx803), so Ollama uses its **Vulkan**
  backend. Vulkan is in the standard `ollama/ollama` image and is on by
  default when the container sees a GPU.
- Talos needs the `siderolabs/amdgpu` system extension (driver modules and
  firmware, available since Talos 1.9). The CPU is Intel, so no `amd-ucode`.
- `generic-device-plugin` (kube-system) advertises every `/dev/dri/renderD*`
  as `devic.es/gpu` (the plugin's default domain). Only a node with a real GPU driver has a render node, so
  only worker-02 has one and the Ollama pod lands there by itself.
- Models live on an `openebs-hostpath` volume on worker-02's system disk
  (re-downloadable, so not on Mayastor). `pull-models` pulls `ollama.models` from values.yaml on start.

Already checked on the host (2026-12-30): kernel 6.17 (IOMMU on by default
since 6.8), VT-d active with interrupt remapping, and IOMMU group 50 holds
only the card (02:00.0) and its HDMI audio (02:00.1). Host's amdgpu driver
currently owns the card.

## What to expect

8 GB of VRAM fits an 8B model at 4-bit with an 8k context. llama.cpp's
Vulkan benchmark on an RX 470 gives about 40 tokens/s generation and about
200 tokens/s prompt reading for a 7B Q4_0 model
([llama.cpp discussion 10879](https://github.com/ggml-org/llama.cpp/discussions/10879)).
Ollama on a passed-through card should be close to that; treat it as an
estimate until measured.

| Model | Size | Use |
|---|---|---|
| `qwen3:8b` (default) | ~5.2 GB | general chat, tool calling |
| `qwen3:4b` | ~2.5 GB | faster, room for a 32k context (HolmesGPT) |
| `gemma3:4b` | ~3.3 GB | chat, reads images |
| `qwen2.5-coder:7b` | ~4.7 GB | code |

Anything above ~8B at 4-bit spills onto the CPU and gets much slower.

## Setup

Every step that restarts worker-02 waits until all Mayastor volumes are
Online. The host reboot also restarts the other guests on hp-z-server-a
(Home Assistant, WordPress, cloudflared).

### 1. Talos: add the amdgpu extension (reboots worker-02)

```sh
cd proxmox-talos
NODE=$(kubectl get node talos-worker-02 \
  -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}')
talosctl -n "$NODE" get extensions   # note the current ones
```

Make a schematic with the current extensions plus amdgpu (edit the list):

```sh
cat > /tmp/schematic.yaml <<'EOF'
customization:
  systemExtensions:
    officialExtensions:
      - siderolabs/qemu-guest-agent   # keep every extension listed above
      - siderolabs/iscsi-tools
      - siderolabs/amdgpu
EOF
ID=$(curl -s -X POST --data-binary @/tmp/schematic.yaml \
  https://factory.talos.dev/schematics | sed 's/.*"id":"\([^"]*\)".*/\1/')
echo "$ID"
talosctl -n "$NODE" upgrade --preserve \
  --image "factory.talos.dev/installer/$ID:v1.9.2"
```

`--preserve` keeps the EPHEMERAL partition (`/var/openebs`, which holds the
Ollama models and the Mayastor etcd member on this node). Check afterwards that
`talosctl -n "$NODE" get extensions` lists `amdgpu`.

Keep this installer image for later Talos upgrades of worker-02
(`factory.talos.dev/installer/<ID>:<new version>`), or the GPU driver goes
away with the upgrade.

Once Terraform manages the Talos images ([talos-terraform.md](talos-terraform.md)),
this is recorded in Git: worker-02 has `"talos_extensions": ["siderolabs/amdgpu"]`
in `config/vars/homelab.json`, and upgrades keep the extension by themselves.

### 2. Proxmox: give the card to VM 302 (reboots hp-z-server-a)

On hp-z-server-a, check the audio function's ID first:

```sh
lspci -nn -s 02:00          # expect 1002:67df and (usually) 1002:aaf0
qm config 302 | grep -E 'machine|bios|balloon|hostpci'
```

Then let vfio-pci take the card at boot instead of the host's amdgpu (use
the IDs `lspci` printed):

```sh
printf 'vfio\nvfio_iommu_type1\nvfio_pci\n' >> /etc/modules
cat > /etc/modprobe.d/vfio.conf <<'EOF'
options vfio-pci ids=1002:67df,1002:aaf0
softdep amdgpu pre: vfio-pci
EOF
printf 'blacklist amdgpu\nblacklist radeon\n' > /etc/modprobe.d/blacklist-gpu.conf
update-initramfs -u -k all
proxmox-boot-tool refresh
qm set 302 -hostpci0 0000:02:00
reboot
```

The host loses its local screen output (it has no other GPU); the web UI and
SSH are unaffected. `hostpci0` without `pcie=1` works on the VM's current
i440fx machine type; switching to q35 isn't needed for compute.

After the reboot:

```sh
lspci -nnk -s 02:00         # Kernel driver in use: vfio-pci
```

and in the cluster:

```sh
talosctl -n "$NODE" dmesg | grep -i amdgpu | tail
kubectl get node talos-worker-02 -o jsonpath='{.status.allocatable.devic\.es/gpu}'   # 1
```

When VM 302 starts, the host logs `failed to reset PCI device 0000:02:00.0`.
Polaris has no clean function reset; on the first VM start after a host boot
the card still came up fine in Talos (2026-12-30). Restarting only the VM
(not the host) is untested: if amdgpu then fails in `talosctl dmesg` or
`/dev/dri/renderD128` is missing, restart the host.

### 3. Ollama

Merge the PR that adds `addons/ollama` after step 2. Before that the pod
would sit Pending and ArgoCD would show the app Degraded. Once ArgoCD syncs
it, check:

```sh
kubectl -n ollama logs deploy/ollama -c ollama | grep -i -E 'inference compute|vulkan'
kubectl -n ollama logs deploy/ollama -c pull-models
kubectl -n ollama exec deploy/ollama -c ollama -- ollama run qwen3:8b --verbose "Say hi"
kubectl -n ollama exec deploy/ollama -c ollama -- ollama ps    # PROCESSOR: 100% GPU
```

`--verbose` prints the eval rate (tokens/s). The API is
`http://ollama.ollama.svc.cluster.local:11434` (also OpenAI-style under
`/v1`). It has no login, so it stays a ClusterIP service; use
`kubectl -n ollama port-forward svc/ollama 11434` to reach it from the Mac.
For a chat page with a login, see `docs/librechat.md`.
