# llama.cpp on the RX 470 (hp-z-server-a)

hp-z-server-a has a Sapphire RX 470 (Polaris 10, 8 GB). It is passed through
to talos-worker-02 (VM 302), and `addons/llama-cpp` runs one llama.cpp server
on it that both **HolmesGPT** and **LibreChat** use. It replaced Ollama
(2026-12-31), and HolmesGPT's own CPU-only llama.cpp.

- ROCm no longer supports Polaris (gfx803), so this is llama.cpp's **Vulkan**
  build (`ghcr.io/ggml-org/llama.cpp:server-vulkan-<build>`).
- Talos needs the `siderolabs/amdgpu` system extension (driver modules and
  firmware, available since Talos 1.9). The CPU is Intel, so no `amd-ucode`.
- `gpu-device-plugin` (kube-system, squat's generic-device-plugin) advertises
  every `/dev/dri/renderD*` as `devic.es/gpu` (the plugin's default domain).
  Only a node with a real GPU driver has a render node, so only worker-02 has
  one.
- The model is downloaded from Hugging Face on first start onto an
  `openebs-hostpath` volume on worker-02's system disk (re-downloadable, so
  not on Mayastor).
- API: `http://llama-cpp.llama-cpp.svc.cluster.local:8080/v1` (OpenAI-style),
  no login, ClusterIP only. The network policy lets in only Holmes and
  LibreChat (enforced once Cilium is on).

Already checked on the host (2026-12-30): kernel 6.17 (IOMMU on by default
since 6.8), VT-d active with interrupt remapping, and IOMMU group 50 holds
only the card (02:00.0) and its HDMI audio (02:00.1). Host's amdgpu driver
currently owns the card.

## What to expect

One model is loaded at a time, and one request runs at a time
(`--parallel 1`), so HolmesGPT and LibreChat queue behind each other.

The default is **Qwen3-4B-Instruct-2507** (Q4_K_M, Apache-2.0) with a 32k
context, because HolmesGPT's prompts (tool descriptions plus tool output)
need about that much. VRAM budget on 8 GB:

| Part | Size |
|---|---|
| Weights, Q4_K_M | ~2.5 GB |
| KV cache, 32768 tokens at q8_0 | ~2.4 GB (f16 would be ~4.8 GB) |
| Compute buffers | ~0.5 GB |
| **Total** | **~5.5 GB** |

An 8B model (~5 GB of weights) only fits with a 16k context, which is too
small for HolmesGPT, so the shared server uses the 4B model. To change the
model, edit `llamaCpp.hfRepo` / `alias` / `ctxSize` in
`addons/llama-cpp/values.yaml`, and keep HolmesGPT's `modelList` and
`OVERRIDE_MAX_CONTENT_SIZE` and LibreChat's `defaultModels` in step.

Speed is an estimate until measured: llama.cpp's Vulkan benchmark on an
RX 470 gives about 40 tokens/s generation and about 200 tokens/s prompt
reading for a 7B Q4_0 model
([llama.cpp discussion 10879](https://github.com/ggml-org/llama.cpp/discussions/10879));
a 4B model should be faster. Ollama ran qwen3:8b at ~30 tokens/s here. A full
32k HolmesGPT prompt can take a minute or two to read the first time;
llama.cpp reuses the cached prefix on the next call.

Later, more GPUs or a model split across servers (llama.cpp RPC,
`rpc-server` on the other nodes plus `--rpc` here) build on this server; no
change to HolmesGPT or LibreChat is needed apart from the model name.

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
llama.cpp models and the Mayastor etcd member on this node). Check afterwards that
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

### 3. llama.cpp

ArgoCD syncs `addons/llama-cpp`. The pod waits for `devic.es/gpu` (and, on
the switch from Ollama, for the Ollama pod to be gone), then downloads the
model (~2.5 GB) before `/health` turns ready. Check:

```sh
kubectl get node talos-worker-02 -o jsonpath='{.status.allocatable.devic\.es/gpu}'; echo   # 1
kubectl -n llama-cpp get pods,pvc
kubectl -n llama-cpp logs deploy/llama-cpp | grep -i -E 'vulkan|offloaded|KV|error' | head -20
```

The log should name the RX 470 as a Vulkan device and say
`offloaded 37/37 layers to GPU`. Then a quick test with tokens/s:

```sh
kubectl -n llama-cpp port-forward svc/llama-cpp 8080 &
curl -s localhost:8080/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-4b","messages":[{"role":"user","content":"Say hi"}]}' \
  | python3 -c 'import sys,json; r=json.load(sys.stdin); print(r["choices"][0]["message"]["content"]); print(r.get("timings"))'
kill %1
```

`timings.predicted_per_second` is generation speed. Prometheus-style
metrics are at `/metrics`.

If `allocatable devic.es/gpu` shows 0 or nothing while the card is fine
(`talosctl dmesg | grep amdgpu`), restart the plugin:
`kubectl -n kube-system rollout restart ds/gpu-device-plugin`.

If llama.cpp fails to start with a flash-attention or KV-cache error, set
`cacheType: f16` and `ctxSize: 16384` in `addons/llama-cpp/values.yaml` as a
stopgap (f16 at 32k would not fit next to the model).

### Going back to Ollama

Revert the PR that added `addons/llama-cpp`. ArgoCD then removes llama.cpp,
brings Ollama back (it pulls qwen3:8b again, ~5 GB) and HolmesGPT's CPU
llama.cpp, and LibreChat points at Ollama again.
