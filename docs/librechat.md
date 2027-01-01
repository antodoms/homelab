# LibreChat: chat page for the homelab LLM

`addons/librechat` runs [LibreChat](https://github.com/danny-avila/LibreChat)
(MIT licence) at **https://ai.homelab.home**, talking to the shared in-cluster
llama.cpp server on the GPU (`addons/llama-cpp`, see `docs/llama-cpp-gpu.md`),
the same one HolmesGPT uses. Sign-in is Zoho only, and only
one Zoho email is let in.

Why LibreChat and not Open WebUI: Open WebUI's own licence is not OSI-approved
and has a branding clause; LibreChat is plain MIT. Its database, MongoDB, is
under the SSPL (source-available, not OSI), the same as MediaFusion's.

## How it's reached

Like Grafana, ArgoCD and Wazuh: an HTTPRoute on `homelab-gateway` (Envoy
Gateway, HTTPS listener, the homelab CA's wildcard certificate). It is only
reachable on the home network; nothing here opens it to the internet. A phone
needs to be on the home Wi-Fi (or a VPN into it), use AdGuard for DNS, and
trust the homelab CA, the same as for `grafana.homelab.home`.

DNS: `ai.homelab.home` must resolve to the gateway's address, like the other
`*.homelab.home` names. If those come from a wildcard record on the local DNS
server, nothing to do; if each name is listed one by one, add `ai` the same
way as `grafana`.

The llama.cpp API itself stays a ClusterIP service with no route. LibreChat calls
it inside the cluster.

## Who can sign in

- No password accounts, no sign-up form, no password reset
  (`ALLOW_EMAIL_LOGIN`, `ALLOW_REGISTRATION`, `ALLOW_PASSWORD_RESET` false).
- The login page sends you straight to Zoho (`OPENID_AUTO_REDIRECT`).
- After Zoho, LibreChat reads the email from Zoho's userinfo and compares it
  with `librechat.oidc.allowedEmail` (`OPENID_REQUIRED_ROLE`, path `email`,
  token kind `userinfo`). Any other Zoho account is refused before an account
  is created. The match is exact, so use the email exactly as Zoho shows it.
- More people: make `allowedEmail` a list (or a comma-separated string).
  Each listed person signs in with their own Zoho account; their LibreChat
  account is made on their first sign-in. Removing an email stops new
  sign-ins at once; a session already open lasts until it expires.

  ```yaml
  librechat:
    oidc:
      allowedEmail:
        - <first email>
        - <second email>
  ```

## Setup (once)

### 1. Zoho client

In the [Zoho API Console](https://api-console.zoho.com/): **Add Client**,
**Server-based Applications**.

- Client name: `LibreChat`
- Homepage URL: `https://ai.homelab.home`
- Authorized Redirect URIs: `https://ai.homelab.home/oauth/openid/callback`

Copy the Client ID and Client Secret.

### 2. Secrets in SOPS

Make six random values on the Mac:

```sh
for n in credsKey jwtSecret jwtRefreshSecret sessionSecret mongoPassword; do
  echo "$n: $(openssl rand -hex 32)"; done
echo "credsIv: $(openssl rand -hex 16)"
```

`credsKey` must be 64 hex characters and `credsIv` 32. Keep `mongoPassword`
hex (it goes into a URL).

Then `sops config/secrets/homelab.enc.yaml` and add a top-level block:

```yaml
librechat:
  oidc:
    clientId: <Zoho Client ID>
    clientSecret: <Zoho Client Secret>
    allowedEmail: <your Zoho login email>
  secrets:
    credsKey: <64 hex>
    credsIv: <32 hex>
    jwtSecret: <hex>
    jwtRefreshSecret: <hex>
    sessionSecret: <hex>
    mongoPassword: <hex>
```

Commit and push. Until these exist, the `librechat` ArgoCD app shows a
render error naming the missing key, and nothing is deployed.

The Mongo root user is created from `mongoPassword` only on an empty volume.
To change it later, change it inside Mongo too.

### 3. Check

```sh
kubectl -n librechat get pods,pvc
kubectl -n librechat logs deploy/librechat | tail -20
```

Open https://ai.homelab.home, sign in with Zoho, pick **llama.cpp** and
`qwen3.5-4b` (or `qwen3.5-9b`).

## Models and photos

Both models read photos as well as text (attach them with **+**). On their
own they answer in text only; with **Photo tools** turned on (below) they
can also make a collage or edit photos and show you the picture.

| Model | Use it for | Context | Notes |
|---|---|---|---|
| `qwen3.5-4b` | Everyday chat, quick photo questions | 32k tokens | Always loaded, shared with HolmesGPT, answers without thinking first |
| `qwen3.5-9b` | Photos and harder questions | 16k tokens | Thinks before it answers (up to 2048 tokens), so replies take longer |

Only one model fits on the GPU at a time. Picking the other one unloads the
current one first: expect a wait of several seconds to a minute, and on its
first use the 9B downloads (~6.6 GB) before it answers. HolmesGPT switches
the GPU back to the 4B the next time it runs.

Each photo is cut to at most 1024 tokens, so about 10 photos fit in one 4B
or 9B chat. LibreChat stops at 10 files per message.

## Photo tools

A small tool server (`files/photo-tools` in `addons/librechat`) runs as a
sidecar in the LibreChat pod and gives the model three tools:

| Tool | What it does |
|---|---|
| `make_collage` | Ready-made collage of the latest uploaded photos (or chosen ones): `mosaic` (keeps each photo's shape), `grid` or `hero` (first photo big); canvas `story` 1080x1920 (phone status), `portrait`, `square` or `landscape`; optional caption, background colour, gaps and rounded corners |
| `run_python` | Runs a Python script the model writes (standard library + Pillow) on the photos, for anything else: crop, rotate, resize, add text, convert |
| `list_photos` | Numbers the recent uploads (#1 = newest) so the model can pick some |

The finished picture appears in the chat as an image you can open and save.

### How to use it

1. Start a new chat, pick **llama.cpp** and a model (`qwen3.5-9b` follows
   longer instructions better; `qwen3.5-4b` is quicker).
2. Under the message box, open the MCP servers menu and tick **Photo
   tools**. It stays on for that chat.
3. Attach the photos with **+** (up to 10 per message) and ask, e.g.
   "Make a collage of these for my WhatsApp status with the caption Happy
   5th anniversary".

Notes:

- "The latest upload" means the photos uploaded within 10 minutes of the
  newest one, in upload order. Upload the collage's photos together, and
  ask for the collage after uploading them. To use older photos, ask the
  model to list them first and pick by number.
- The model also sees each photo, which uses ~1024 tokens each; 10 photos
  fit in a new chat. If a long chat runs out of room, start a new one.
- Captions can't show emoji (the built-in font has none); they are left out.
- The ready-made collage is reliable. Scripts the model writes for
  `run_python` can be wrong, especially from the 4B; if one fails, ask
  again or use the 9B.

### What the tools can reach

- **Photos**: LibreChat saves chat photos on its uploads volume under
  `images/<user id>/`. The sidecar mounts only that folder, read-only, and
  LibreChat tells it which user is asking (`X-User-Id`), so it only lists
  that user's photos. A script can read any file in that folder; with more
  than one user, each user's script could read the others' photos.
- **Network**: none. The server listens on `127.0.0.1:8000` only, so only
  LibreChat in the same pod can call it (no Service, no route). Each job
  (collage or script) runs in a child process that first installs a
  seccomp filter refusing network sockets (and `io_uring`, `ptrace`,
  namespaces, mounts, BPF, keyrings). This works without Cilium; the
  cluster's NetworkPolicies are not enforced until Cilium is on, so they
  aren't relied on here.
- **Cluster and secrets**: the pod gets no service account token; the
  sidecar has no LibreChat or Mongo secrets in its environment, runs as its
  own user (10001), with a read-only root filesystem and no capabilities.
- **Limits per job**: ~1.2 GB memory, 60 s CPU, 90 s wall time, 100 MB per
  file, 64 processes; one job at a time. The job's folder (on a 1 GiB
  emptyDir) is deleted when it ends, and leftovers when the sidecar starts.
  The sidecar's own limit is 2 CPU / 1.5 GiB.
- **Downloads**: an init container installs Pillow from PyPI on each pod
  start, pinned by version and SHA-256 (`photoTools.pillow` in
  `values.yaml`). Nothing else is fetched; no photo leaves the pod.

Why not a VM or LibreChat's code interpreter: LibreChat's "Run code" talks to
the Code Interpreter API (now open source, Apache-2.0), but that is five
services plus Redis and S3 storage, and its sandbox wants KVM for real
isolation. A sidecar with one ready-made tool suits one GPU and small models
better. Turn it all off with `photoTools.enable: false`.

### Check

```sh
kubectl -n librechat get pods
kubectl -n librechat logs deploy/librechat -c photo-tools | tail
```

The log shows `photo-tools listening on 127.0.0.1:8000` and one line per
tool call. LibreChat's own log shows the `photo-tools` MCP server connecting.

## What stays at home

Nothing typed, uploaded or said in the chat is sent outside the home
network; checked against LibreChat v0.9.0's config (2027-01-01):

- **Models**: `ENDPOINTS=custom` and one custom endpoint, the in-cluster
  llama.cpp. No cloud providers or API keys are configured.
- **Files and photos**: stored on the local `librechat-uploads` volume
  (the default `local` file strategy), sent only to llama.cpp as part of a
  message. No S3/Firebase/Azure storage, no RAG API, no OCR service.
- **Photo tools**: run inside the LibreChat pod with no network (see
  above).
- **Turned off in `librechat.yaml`**: web search (it works without a key
  through a public search API, so it would send search terms out), the code
  interpreter (LibreChat's hosted service), file search, adding MCP servers
  from the page, and the browser's speech-to-text and read-aloud (Safari and
  Chrome send that audio/text to Apple or Google). These are defaults for
  the user's settings; leave them off in Settings > Speech.
- **Telemetry**: LibreChat's OpenTelemetry, RUM and product tracking are off
  unless configured, and none is. Google Tag Manager (`ANALYTICS_GTM_ID`) is
  not set. HolmesGPT has `enableTelemetry: false`.
- **What does go out**: the Zoho sign-in (login only, no chat content) and
  llama.cpp's model downloads from Hugging Face (files in, nothing sent).

A network policy that blocks LibreChat's outgoing traffic apart from Zoho
would enforce this, but policies only take effect once Cilium is on.

## Notes

- One GPU, one request at a time (`--parallel 1`), shared with HolmesGPT, so
  conversation titles are off: a title request would queue behind the answer.
  A chat can also wait while HolmesGPT is mid-investigation.
- The 4B stays loaded; only switching to the 9B (or back) has a load wait.
- Older chats name `qwen3:8b` (Ollama) or `qwen3-4b` (text-only, replaced
  2027-01-01); pick `qwen3.5-4b` on llama.cpp to continue them.
- Chat history is in MongoDB on Mayastor (`mayastor-sc`, 3 copies); uploads
  on a small Mayastor volume too.
- Mongo 5+ needs AVX. The Talos VMs use `cpu_type = "host"`. If the Mongo pod
  crashes with an AVX/illegal instruction message, that node's CPU lacks it.
- Upgrades: bump `librechat.image` (and `appVersion`) in
  `addons/librechat/values.yaml`; read the release notes for config changes.
