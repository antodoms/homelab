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
- Models are downloaded from Hugging Face on first use onto an
  `openebs-hostpath` volume on worker-02's system disk (re-downloadable, so
  not on Mayastor).
- API: `http://llama-cpp.llama-cpp.svc.cluster.local:8080/v1` (OpenAI-style),
  no login, ClusterIP only. The network policy lets in only Holmes and
  LibreChat (enforced once Cilium is on).

Already checked on the host (2026-12-30): kernel 6.17 (IOMMU on by default
since 6.8), VT-d active with interrupt remapping, and IOMMU group 50 holds
only the card (02:00.0) and its HDMI audio (02:00.1). The card is passed
through to VM 302, so the host no longer uses it.

## What to expect

llama.cpp runs in **router mode**: one server lists several models (the
presets in `llamaCpp.models`, `addons/llama-cpp/values.yaml`) and loads the
one a request names. `--models-max 1`: only one fits on the 8 GB card, so a
request for another model unloads the current one first, and requests wait
in line meanwhile. One request runs at a time (`--parallel 1`), so
HolmesGPT and LibreChat queue behind each other.

The two Qwen models are **Qwen3.5** (Apache-2.0, 2026), which reads photos as well
as text. With `hf-repo`, llama.cpp downloads each model's vision projector
(`mmproj-F16.gguf`) with it. Qwen3.5 has full attention in only 8 of its 32
layers; the others are linear-attention layers with a fixed-size state, so
the KV cache is a quarter of a normal model's.

| Model | Role | Context | Weights (Q4_K_M) | Projector | KV cache (q8_0) | Est. total |
|---|---|---|---|---|---|---|
| `qwen3.5-4b` | Default, loaded at start, HolmesGPT | 32k | 2.55 GiB | 0.63 GiB | 0.53 GiB | ~4.7 GiB |
| `qwen3.5-9b` | Photos and harder questions, LibreChat only | 16k | 5.29 GiB | 0.86 GiB | 0.27 GiB | ~7.4 GiB |
| `gpt-oss-20b` | Scripts and harder text questions, LibreChat only, **no photos** | 32k | ~12 GiB (MXFP4), split GPU + RAM | none | ~0.4 GiB | ~6-7 GiB on the GPU, the rest in RAM |
| `qwen4-35b-a3b` | Smartest model here, photos and hard questions, LibreChat only | 32k | ~32 GB file (UD-IQ4_XS), ~21-25 GB loaded, split GPU + RAM | yes | small (hybrid attention) | ~6-7 GiB on the GPU, the rest in RAM |

Weights and projector are the file sizes on Hugging Face (unsloth's GGUFs);
the totals add an estimated ~1 GiB of compute buffers and are unmeasured.
Layers aren't pinned to the GPU: llama.cpp's `--fit` (on by default) counts
the projector's worst case and puts as many layers on the GPU as fit, with
a 1 GiB margin (384 MiB for the 9B), and leaves any rest on the CPU instead
of failing. The log line `offloaded N/33 layers to GPU` shows how it went;
if the 9B shows fewer than 33, it runs slower but works.

The 4B answers without thinking first (`reasoning = off`), which keeps
HolmesGPT's tool calls quick. The 9B thinks, capped at 2048 tokens
(`reasoning-budget`). Each photo is limited to 768 tokens
(`--image-max-tokens`), so about 10 photos fit in one chat.

The models only reply in text: they can describe and compare photos, not
make images.

### gpt-oss 20B (GPU + RAM)

`gpt-oss-20b` is OpenAI's open-weight model (Apache-2.0,
[ggml-org/gpt-oss-20b-GGUF](https://huggingface.co/ggml-org/gpt-oss-20b-GGUF)).
It is a mixture-of-experts model: 21B parameters, of which only ~3.6B are
used for each token. Its ~12 GB file doesn't fit on the 8 GB card, so
`--fit` keeps the attention layers and KV cache on the GPU and moves expert
weights into normal RAM, where the CPU runs them (8 threads). On a similar
8 GB card (a CUDA Quadro K5200) this gave 15-16 tokens/s at 16k context
([report](https://github.com/1Our/gpt-oss-20b-kepler-k5200)); on the RX 470
with Vulkan it is untested. Its log line shows how many layers went to the
GPU and how much stayed on the CPU.

First measurement (2027-01-01, with mmap): prompt 98 tok/s, generation
5.4 tok/s, no errors. The log warned that CPU-side weights were mmapped,
which stops llama.cpp repacking them for its AVX2 kernels, so the preset now
sets `load-mode = none` (weights read into RAM) and `log-verbosity = 4` to
show how `--fit` split the model. The worker's CPU has AVX2/FMA (checked
from a pod), so the VM's CPU type isn't the limit.

It reads text only. It always thinks before it answers; the preset sets
`reasoning_effort` to `low` (in `chat-template-kwargs`) to keep that short.
Use `medium` for harder code, at the cost of slower replies. The pod's
memory limit is 20 GiB for it (talos-worker-02 has 72 GB). The first pick
downloads ~12 GB.

### Qwen4 35B-A3B (GPU + RAM)

`qwen4-35b-a3b` is Alibaba's Qwen4 (Apache-2.0, December 2026,
[unsloth/Qwen4-35B-A3B-GGUF](https://unsloth.ai/docs/models/qwen4-35b-a3b)),
the smartest model that fits this server. On Artificial Analysis'
Intelligence Index v5 it scores 25; Claude Opus 5.5 scores 58, and the best
downloadable models (~32) need 300 GB or more. It reads photos.

Like gpt-oss it is a mixture of experts: 35B parameters, ~3B used per
token, so `--fit` keeps attention and the KV cache on the RX 470 and runs
the experts from RAM (8 threads). Its file also holds ~20B "per-layer token
embedding" parameters, of which only a few rows are read per token; the
preset keeps them on the CPU (`override-tensor`) and reads them from disk
on demand (`lazy-mode = on`, which needs `load-mode = mmap`), as unsloth
recommends. So it uses ~21-25 GB of RAM + VRAM, not the file's ~32 GB
(unsloth's figures; unmeasured here). The pod's memory limit is 32 GiB for
it. Only one model is loaded at a time, so this replaces whichever was
loaded. llama.cpp supports it (`qwen4exp`) from the pinned build b11749.

It thinks before it answers, capped at 2048 tokens. Speed is untested;
expect it in the range of gpt-oss. If it is too slow, a 12-16 GB NVIDIA
card would keep more of it on the GPU.

Threads and the KV cache type are in the preset's `[*]` section, not on the
command line, because command-line options win over a model's own
settings; that is how gpt-oss gets 8 threads while the others keep 4.

To change a model, edit its entry in `llamaCpp.models`; the 4B's name and
context are also in HolmesGPT's `modelList` and `OVERRIDE_MAX_CONTENT_SIZE`,
and LibreChat lists the names in `defaultModels`.

Router mode also has API calls to download, load, unload and delete models
(`/models`). Like the chat API they have no login; only HolmesGPT and
LibreChat are allowed in by the network policy, once it is enforced.

Speed is an estimate until measured: llama.cpp's Vulkan benchmark on an
RX 470 gives about 40 tokens/s generation and about 200 tokens/s prompt
reading for a 7B Q4_0 model
([llama.cpp discussion 10879](https://github.com/ggml-org/llama.cpp/discussions/10879)).
Qwen3-4B (text only, before 2027-01-01) ran at 39.8 tokens/s here, and
Ollama's qwen3:8b at ~30. A full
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

ArgoCD syncs `addons/llama-cpp`. The pod waits for `devic.es/gpu`, starts
the router (its `/health` is ready straight away), then downloads and loads
the 4B in the background (~3.4 GB with its projector, a few minutes). The 9B
(~6.6 GB) downloads the first time someone picks it. Check:

```sh
kubectl get node talos-worker-02 -o jsonpath='{.status.allocatable.devic\.es/gpu}'; echo   # 1
kubectl -n llama-cpp get pods,pvc
kubectl -n llama-cpp port-forward svc/llama-cpp 8080 &
curl -s localhost:8080/models | python3 -c 'import sys,json; [print(m["id"], m["status"]["value"], m.get("architecture",{}).get("input_modalities")) for m in json.load(sys.stdin)["data"]]'
```

`qwen3.5-4b` should go from `downloading` to `loaded` with
`['text', 'image']`. The model's own log lines are in the pod log:

```sh
kubectl -n llama-cpp logs deploy/llama-cpp | grep -i -E 'vulkan|offloaded|mmproj|fit|error' | head -30
```

They should name the RX 470 as a Vulkan device and say
`offloaded 33/33 layers to GPU`. Then a text test and a photo test with a
public test picture (a 1969 newspaper front page from llama.cpp's repo):

```sh
curl -s localhost:8080/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"qwen3.5-4b","messages":[{"role":"user","content":"Say hi"}]}' \
  | python3 -c 'import sys,json; r=json.load(sys.stdin); print(r["choices"][0]["message"]["content"]); print(r.get("timings"))'

curl -s -o /tmp/test-1.jpeg https://raw.githubusercontent.com/ggml-org/llama.cpp/b11749/tools/mtmd/test-1.jpeg
python3 - <<'PY' > /tmp/photo-test.json
import base64, json
img = base64.b64encode(open("/tmp/test-1.jpeg", "rb").read()).decode()
print(json.dumps({"model": "qwen3.5-4b", "messages": [{"role": "user", "content": [
  {"type": "text", "text": "What is the headline of this newspaper?"},
  {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + img}}]}]}))
PY
curl -s localhost:8080/v1/chat/completions -H 'Content-Type: application/json' -d @/tmp/photo-test.json \
  | python3 -c 'import sys,json; r=json.load(sys.stdin); print(r["choices"][0]["message"]["content"]); print(r.get("timings"))'
```

The answer should be "MEN WALK ON MOON". Run the photo test again with
`"model": "qwen3.5-9b"` (in `/tmp/photo-test.json`) to check the 9B: the
first time it downloads, then swaps in, so it can take several minutes.
Afterwards, check its `offloaded N/33` line in the log.

For gpt-oss (the first run downloads ~12 GB, so allow 10 minutes or more):

```sh
curl -s -m 1800 localhost:8080/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"gpt-oss-20b","messages":[{"role":"user","content":"Write a Python function that checks whether a number is prime."}]}' \
  | python3 -c 'import sys,json; r=json.load(sys.stdin); print(r["choices"][0]["message"]["content"]); print(r.get("timings"))'
kubectl -n llama-cpp logs deploy/llama-cpp | grep -i -E 'gpt-oss|offloaded|fit|CPU_Mapped|Vulkan0 model buffer|error' | tail -20
```

For Qwen4 (the first run downloads ~32 GB, so allow 30 minutes or more):

```sh
curl -s -m 3600 localhost:8080/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"qwen4-35b-a3b","messages":[{"role":"user","content":"Write a Python function that checks whether a number is prime."}]}' \
  | python3 -c 'import sys,json; r=json.load(sys.stdin); print(r["choices"][0]["message"]["content"]); print(r.get("timings"))'
kubectl -n llama-cpp logs deploy/llama-cpp | grep -i -E 'qwen4|offloaded|fit|lazy|CPU_Mapped|Vulkan0 model buffer|error' | tail -20
kubectl -n llama-cpp top pod
```

Finish with `kill %1`.

`timings.predicted_per_second` is generation speed. Prometheus-style
metrics are at `/metrics?model=qwen3.5-4b`.

The text-only Qwen3-4B from before router mode stays in `/models` (about
2.5 GB). Once the new models work, delete it:

```sh
kubectl -n llama-cpp exec deploy/llama-cpp -- sh -c 'ls /models; find /models -maxdepth 1 -iname "*qwen3-4b-instruct-2507*" -exec rm -rv {} +'
```

If `allocatable devic.es/gpu` shows 0 or nothing while the card is fine
(`talosctl dmesg | grep amdgpu`), restart the plugin:
`kubectl -n kube-system rollout restart ds/gpu-device-plugin`.

If a model fails to load with a flash-attention or KV-cache error, set
`cacheType: f16` in `addons/llama-cpp/values.yaml` as a stopgap (the KV
cache doubles: ~1 GiB for the 4B at 32k).

If only gpt-oss fails with a flash-attention or KV-cache error (its
attention "sinks" are newer in the Vulkan backend), give it its own
`cache-type-k: f16` and `cache-type-v: f16` under its `options` instead; if
it still fails, add `flash-attn: "off"` there too. If it is killed for
memory (`OOMKilled` in `kubectl -n llama-cpp describe pod`), raise
`resources.limits.memory`. If it is too slow to be useful, remove its entry
from `llamaCpp.models`, `defaultModels` and the LibreChat model spec, and
delete its files from `/models/hf`.

If Qwen4 is killed for memory (`OOMKilled`), raise
`resources.limits.memory` if worker-02 has room, or switch it to the
smaller `UD-IQ3_XXS` (~29 GB file, ~17-19 GB loaded). If it fails to load
with an unknown option or architecture error, bump the llama.cpp image. To
drop it, remove its entry from `llamaCpp.models`, `defaultModels` and the
LibreChat model spec, and delete its files from `/models/hf`.

If the 9B fails with an out-of-memory error while reading a photo, lower
`imageMaxTokens` (for example to 512), or switch the 9B to `Q4_K_S`
(0.27 GiB smaller).

### Going back to the text-only model

Revert the PR that switched to router mode (2027-01-01): llama.cpp then
serves Qwen3-4B-Instruct-2507 again (still in `/models` unless deleted,
otherwise downloaded again), and HolmesGPT and LibreChat go back to
`qwen3-4b`.

