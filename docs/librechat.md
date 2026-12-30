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
`qwen3-4b`.

## Notes

- One GPU, one request at a time (`--parallel 1`), shared with HolmesGPT, so
  conversation titles are off: a title request would queue behind the answer.
  A chat can also wait while HolmesGPT is mid-investigation.
- llama.cpp keeps the model loaded all the time, so there is no load wait.
- Chats from before the switch (2026-12-31) name `qwen3:8b` on the Ollama
  endpoint; pick `qwen3-4b` on llama.cpp to continue them.
- Chat history is in MongoDB on Mayastor (`mayastor-sc`, 3 copies); uploads
  on a small Mayastor volume too.
- Mongo 5+ needs AVX. The Talos VMs use `cpu_type = "host"`. If the Mongo pod
  crashes with an AVX/illegal instruction message, that node's CPU lacks it.
- Upgrades: bump `librechat.image` (and `appVersion`) in
  `addons/librechat/values.yaml`; read the release notes for config changes.
