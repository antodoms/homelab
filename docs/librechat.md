# LibreChat: chat page for the homelab LLM

`addons/librechat` runs [LibreChat](https://github.com/danny-avila/LibreChat)
(MIT licence) at **https://ai.homelab.home**, talking to the shared in-cluster
llama.cpp server on the GPU (`addons/llama-cpp`, see `docs/llama-cpp-gpu.md`),
the same one HolmesGPT uses. Diagrams of how it all connects:
[ai-architecture.md](ai-architecture.md). Sign-in is Zoho only, and only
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

Make nine random values on the Mac:

```sh
for n in credsKey jwtSecret jwtRefreshSecret sessionSecret mongoPassword \
         meiliMasterKey ragDbPassword ragJwtSecret; do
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
    meiliMasterKey: <hex>   # search in old chats
    ragDbPassword: <hex>    # documents: vector database
    ragJwtSecret: <hex>     # documents: LibreChat -> RAG API tokens
```

The last three are needed only while `search.enable` / `documents.enable`
are on in `addons/librechat/values.yaml` (both are, by default). If LibreChat
is already running, add just those three under the existing
`librechat.secrets` with `sops config/secrets/homelab.enc.yaml`, before the
change that turns the features on reaches `main`.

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

The Qwen models read photos as well as text (attach them with **+**);
`gpt-oss-20b` reads text only (Qwen4 reads photos too). On their
own they answer in text only; the **Homelab assistant** (below) also runs
code, so it can make a collage, a PDF or a spreadsheet and give you the file.

| Model | Use it for | Context | Notes |
|---|---|---|---|
| `qwen3.5-4b` | Everyday chat, quick photo questions | 32k tokens | Always loaded, shared with HolmesGPT, answers without thinking first |
| `qwen3.5-9b` | Photos and harder questions | 16k tokens | Thinks before it answers (up to 2048 tokens), so replies take longer |
| `gpt-oss-20b` | Scripts and harder text questions | 32k tokens | **Text only**, can't see photos. Partly runs on the CPU, so slower; thinks briefly first. First use downloads ~12 GB |
| `qwen4-35b-a3b` | The hardest questions, code, photos | 32k tokens | Smartest model here (still well short of Claude Opus). Partly runs on the CPU, so slower; thinks first (up to 2048 tokens). First use downloads ~32 GB |

Only one model fits on the GPU at a time. Picking the other one unloads the
current one first: expect a wait of several seconds to a minute, and on its
first use the 9B downloads (~6.6 GB) before it answers. HolmesGPT switches
the GPU back to the 4B the next time it runs.

Each photo is cut to at most 768 tokens, so about 10 photos fit in one 4B
or 9B chat. LibreChat stops at 10 files per message.

The "Homelab assistant" specs tell LibreChat how much of the chat to
send (`maxContextTokens`: 11.5k for the 9B, 28k for the 4B, 26k for
gpt-oss and Qwen4), because its
built-in table thinks Qwen3.5 has a 262k window. Older turns are dropped
from what the model sees once a chat grows past that, and photos are sent
only with the message they came in (`resendFiles: false`); later turns
reach them through the sandbox. Without this, a long chat filled the 9B's
16k and a reply stopped mid tool call with "maximum output token limit".

## Artifacts (web pages, small apps, diagrams)

Under **+** in a chat, switch on **Artifacts**: the model can then make a
web page, a React app, an SVG drawing or a Mermaid diagram, shown in a panel
next to the chat. Pick the 9B for these; the 4B is weak at code.

LibreChat shows each artifact in a frame that loads a "bundler". By default
that comes from CodeSandbox's servers, and CodeSandbox's part also sent
usage data. Here both come from the `librechat-artifacts` pod
(`templates/artifacts.yaml`):

| Kind | Served from | What it is |
|---|---|---|
| React apps | `https://sandpack.homelab.home` | LibreChat's fork of the Sandpack bundler, telemetry removed (GPL-3.0 / Apache-2.0) |
| HTML, SVG, Markdown, code | `https://<random id>-preview.homelab.home` | CodeSandbox's static preview page (Apache-2.0), fetched from npm and checked against a pinned SHA-512 |
| Mermaid diagrams | the chat page itself | no bundler at all |

Each HTML preview gets its own random name, so:

- **DNS**: every name under `homelab.home` must resolve to the gateway,
  i.e. a wildcard `*.homelab.home` record (AdGuard rewrite). Check with
  `nslookup abc123-preview.homelab.home`. Without it, HTML previews stay
  blank; React apps and diagrams still work.
- **Route**: the `librechat-preview` HTTPRoute takes `*.homelab.home`.
  Exact names (grafana, argocd, ai, ...) always win over a wildcard, so it
  only gets names no other app claims. The gateway's wildcard certificate
  already covers the preview names.
- **Trade-off**: previews run model-written code on a `homelab.home` name,
  so the browser treats them as the same site as the other homelab pages
  (not the same origin: they can't read those pages or their cookies).
  CodeSandbox's default is a different site. Don't ask for artifacts built
  from web pages you don't trust.

## Searching old chats

The search box above the chat list searches titles and messages of all your
chats. LibreChat copies them into Meilisearch (`templates/search.yaml`,
Community Edition, MIT), inside the namespace, with analytics off
(`MEILI_NO_ANALYTICS`). The index is rebuilt from Mongo on LibreChat's
start, so it's on a 2-copy volume and can be deleted at any time.

## Questions about documents

Attach a PDF, Word file, spreadsheet, slides or text file with **+** and
choose **Upload for file search**. LibreChat sends the file to the RAG API, which
cuts it into pieces of ~1000 characters, turns each into an embedding and
stores them in PostgreSQL with pgvector. When you ask, the closest pieces go
to the model with your question. **Upload as text** instead puts the whole
extracted text into the chat, which only suits short files (the 9B has 16k
tokens of context).

All of it runs in the `librechat` namespace (`templates/documents.yaml`):

| Part | What | Licence |
|---|---|---|
| `librechat-rag` | LibreChat's RAG API v0.10.2, "lite" image | MIT |
| `librechat-embeddings` | Hugging Face Text Embeddings Inference, CPU build, model `BAAI/bge-base-en-v1.5` | Apache-2.0, model MIT |
| `librechat-vectordb` | CloudNativePG cluster: PostgreSQL 17 + pgvector, a primary and a standby, 5 Gi each on 2-copy Mayastor | PostgreSQL, operator Apache-2.0 |

- Embeddings are made on CPU, so the GPU stays free for chat. Expect a
  few seconds to a minute per long PDF (not measured here yet).
- The model is English-first. For other languages, set
  `documents.embeddings.model` to a multilingual one (for example
  `Qwen/Qwen3-Embedding-0.6B`, slower); files uploaded before the change
  need uploading again.
- The original files stay on `librechat-uploads`; deleting a file in
  LibreChat deletes its pieces too.
- The RAG API only takes tokens LibreChat signs with `ragJwtSecret`
  (`RAG_JWT_SECRET`), and each user only reaches their own files.

### The vector database (CloudNativePG)

- Two instances, `librechat-vectordb-1` and `-2`: one primary, one standby
  kept up to date by streaming replication. A required anti-affinity puts
  them on different nodes, and the critical-apps rule keeps both off hp-gpu
  ([critical-apps.md](critical-apps.md)), so they run one on each Z440.
- The RAG API connects to `librechat-vectordb-rw`, which always points at
  the primary. If the primary's node fails or is drained, the operator
  promotes the standby (about 30 s) and the Service follows. The old primary
  comes back as the new standby.
- No PodDisruptionBudget (`enablePDB: false`): with two nodes one would
  block every drain. A drain just fails over.
- Status: `kubectl -n librechat get cluster librechat-vectordb` (the
  PRIMARY column), pods with `kubectl -n librechat get pods -l
  cnpg.io/cluster=librechat-vectordb -o wide`. Hand switchover with the
  `kubectl cnpg` plugin: `kubectl cnpg promote librechat-vectordb
  librechat-vectordb-2 -n librechat`.
- While only one Z440 is up, the second instance waits `Pending`; that is
  expected, not a fault.
- The password is `librechat.secrets.ragDbPassword`; CloudNativePG keeps the
  `rag` user's password in step with the `librechat-vectordb-app` Secret.
- Until 2027-01-02 this was a single plain StatefulSet on hp-gpu. Its
  volume `data-librechat-vectordb-0` was left behind (it held only an empty
  database) and can be deleted with
  `kubectl -n librechat delete pvc data-librechat-vectordb-0`.

## Code sandbox

The **Homelab assistant** (the default for new chats) can write and run its
own code on your files, offline, and reach the web only with your OK on each
request. See [sandbox.md](sandbox.md).

## Memory across chats

With the Homelab assistant, say "remember that ..." and the model saves a
short note (the `set_memory` tool); it's then given to the model in every
new chat. Nothing is saved unless asked: there is no background memory
agent, which would need an extra model call on the one GPU.

- See, edit or delete notes under **Settings > Personalization**; turn
  memory off for yourself there too.
- All notes together are capped at 800 tokens
  (`librechat.memory.tokenLimit`), because they're sent with every request
  and the 9B has 16k tokens of context.
- Stored in the in-cluster MongoDB with the chats. There is no Mongo
  backup in this repo yet: losing the Mongo volume loses chats and notes.
- Notes are sent with chats that may use the web tools. Those tools only
  send what the approval card shows, so check the card for personal
  details.

## What stays at home

Nothing typed, uploaded or said in the chat is sent outside the home
network; checked against LibreChat v0.9.0 and RAG API v0.10.2 (2027-01-01):

- **Models**: `ENDPOINTS=custom` and one custom endpoint, the in-cluster
  llama.cpp. No cloud providers or API keys are configured.
- **Files and photos**: stored on the local `librechat-uploads` volume
  (the default `local` file strategy), sent only to llama.cpp as part of a
  message and, for file search, to the in-cluster RAG API and embedding
  server. No S3/Firebase/Azure storage, no outside OCR or embedding service.
- **Search index and document pieces**: Meilisearch and pgvector, both in
  the namespace.
- **Code sandbox**: the model's code runs with no network. Web search,
  downloads and package installs happen only after you approve each one,
  and never in chats that hold your files (see sandbox.md).
- **Turned off in `librechat.yaml`**: web search (it works without a key
  through a public search API, so it would send search terms out), the code
  interpreter (LibreChat's hosted service), adding MCP servers from the
  page, and the browser's speech-to-text and read-aloud (Safari and Chrome
  send that audio/text to Apple or Google). These are defaults for the
  user's settings; leave them off in Settings > Speech.
- **Telemetry**: LibreChat's OpenTelemetry, RUM and product tracking are off
  unless configured, and none is. Google Tag Manager (`ANALYTICS_GTM_ID`) is
  not set. Meilisearch analytics and the `unstructured` document library's
  usage ping (`SCARF_NO_ANALYTICS`, `DO_NOT_TRACK`) are off. The artifact
  bundler is the fork without CodeSandbox's telemetry. HolmesGPT has
  `enableTelemetry: false`.
- **What does go out**:
  - the Zoho sign-in (login only, no chat content);
  - in the code sandbox, only the searches, addresses and package names you
    approve on its card (sandbox.md);
  - model downloads from Hugging Face: llama.cpp's, and the embedding
    model's (~0.5 GB, each time its pod starts). Files in, nothing sent;
  - **artifacts, from your browser**: every preview loads Tailwind CSS from
    `cdn.tailwindcss.com` (LibreChat adds it; it can't be switched off
    without changing LibreChat). The request shows that a preview was
    opened, from your address; the artifact itself isn't sent, as Tailwind
    builds the styles in the browser. React apps also download the public
    npm packages they import (react, recharts, ...) from CodeSandbox's
    package CDN, or jsDelivr/unpkg: package names and versions only. And
    if the model's page itself links an outside font, image or script, the
    browser fetches it like any web page would;
  - the RAG API's document library may download small public language-data
    files the first time it reads some formats (files in).

A network policy that blocks LibreChat's outgoing traffic apart from Zoho
would enforce the server side of this, but policies only take effect once
Cilium is on. The browser-side requests of artifacts would need a
Content-Security-Policy on the preview pages.

## Notes

- One GPU, one request at a time (`--parallel 1`), shared with HolmesGPT, so
  conversation titles are off: a title request would queue behind the answer.
  A chat can also wait while HolmesGPT is mid-investigation.
- The 4B stays loaded; only switching to the 9B (or back) has a load wait.
- Older chats name `qwen3:8b` (Ollama) or `qwen3-4b` (text-only, replaced
  2027-01-01); pick `qwen3.5-4b` on llama.cpp to continue them.
- Chat history is in MongoDB on Mayastor (`mayastor-sc`, 3 copies); uploads
  on a small Mayastor volume too. Document pieces (pgvector) are on two
  Postgres instances with 2 copies each, the search index 2 (`mayastor-sc-2repl`, rebuilt from Mongo).
- Turning a feature off: `artifacts.enable`, `search.enable` or
  `documents.enable: false` in `addons/librechat/values.yaml`. ArgoCD then
  removes its pods; StatefulSet volumes stay until deleted by hand.
- Mongo 5+ needs AVX. The Talos VMs use `cpu_type = "host"`. If the Mongo pod
  crashes with an AVX/illegal instruction message, that node's CPU lacks it.
- Upgrades: bump `librechat.image` (and `appVersion`) in
  `addons/librechat/values.yaml`; read the release notes for config changes.
