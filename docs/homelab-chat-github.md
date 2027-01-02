# Homelab chat and GitHub: reading the repo, opening pull requests

The homelab chat (LibreChat at https://ai.homelab.home, the "Homelab
assistant" models) can read this repository and propose changes to it as
pull requests. You stay in the loop twice: you approve every call in the
chat, and you review and merge every pull request yourself on GitHub.

## What the model gets

| Tool | What it does | Your OK needed |
|---|---|---|
| `github_read` | Files, folder listings or the list of every file on `main`; saved under `repo/` in the chat's folder so `run_code` can search them | Yes, every time (the card shows the paths) |
| `github_pull_request` | A new branch `homelab-chat/<name>-<random>` off `main`, one commit with the complete new files (and deletions), one pull request with you asked to review | Yes, every time (the card shows the title, description and the whole content of every file) |

Both are refused in chats that hold your files (same rule as the web tools,
docs/sandbox.md), so nothing from your photos or documents can end up in
the public repo. `github_read` works as soon as this is deployed, without
an App (anonymous GitHub API: 60 requests an hour from the home address).
`github_pull_request` needs the GitHub App below.

## How it is built

- `images/homelab-sandbox/app/github_server.py` runs as the `github`
  sidecar in the LibreChat pod, on 127.0.0.1:8002. Only the sandbox's MCP
  server calls it. The model's code can't: its runs have no sockets.
- The App's private key is mounted in that container only, readable by its
  user. The sandbox container, where the model's code runs, never has it.
- For every call it asks GitHub for a one-hour installation token limited
  to this repo and to `contents: write` + `pull_requests: write`.
- It refuses, before anything is sent:
  - paths under `.github/`, `.git`, any `secrets/` folder, `*.enc.yaml`,
    `*.sops.*` and `.sops.yaml` (workflows would run code with the repo's
    tokens; SOPS files would be written in plain text);
  - a title, description or file with a private IPv4 address (10.x,
    172.16-31.x, 192.168.x, 100.64-127.x), unless it is written as a range
    like `10.0.0.0/8`: home addresses stay in SOPS (docs/network-addresses.md);
  - text that looks like a private key, an age key or a GitHub, AWS, Slack
    or OpenAI-style token;
  - more than 30 files or 1 MB.
- It never pushes to `main`, never force-pushes, never merges and never
  edits an existing branch: every call is a new branch and a new pull
  request.
- GitHub itself stops the App changing workflow files (it has no Workflows
  permission), and the ruleset below stops it (or anyone holding its key)
  merging into `main` without your review.

## Setup

### 1. Create the GitHub App

On GitHub: your picture > **Settings** > **Developer settings** >
**GitHub Apps** > **New GitHub App**.

- **GitHub App name**: anything free, e.g. `homelab-chat-<your login>`.
- **Homepage URL**: `https://github.com/antodoms/homelab`.
- **Webhook**: untick **Active** (nothing needs to call home).
- **Repository permissions**: **Contents: Read and write**, **Pull requests:
  Read and write**. Metadata becomes Read-only by itself. Leave everything
  else at **No access**: in particular no Workflows, Administration,
  Actions, Secrets or Environments.
- **Organization / Account permissions**: none.
- **Where can this GitHub App be installed?** **Only on this account**.

Pull requests permission alone is not enough: the branch and the commit are
written through the Contents permission.

Then, on the App's page:

1. Note the **App ID** (a number near the top).
2. **Private keys** > **Generate a private key**. A `.pem` file downloads.
   Don't paste it into any chat, including this one.
3. **Install App** > your account > **Only select repositories** >
   `homelab` > **Install**. The address you land on ends in
   `/settings/installations/<number>`: that number is the installation id
   (optional, it is looked up otherwise).

### 2. Put the App in SOPS

```sh
sops config/secrets/homelab.enc.yaml
```

Under the existing `librechat:` key, at the same depth as `oidc:`, add:

```yaml
    github:
        appId: 1234567
        installationId: 12345678
        privateKey: |
            -----BEGIN RSA PRIVATE KEY-----
            ...the lines of the .pem file...
            -----END RSA PRIVATE KEY-----
```

Save, check `git diff` shows only `ENC[...]` values, then delete the `.pem`
from Downloads (GitHub can make a new one; it never shows this one again).
Commit the SOPS file through a pull request as usual. LibreChat restarts by
itself when the Secret changes.

### 3. Protect `main` with a ruleset

The repo has a ruleset called `main-rule`, but it targets no branch, so it
does nothing today. Add one that makes every pull request into `main` need
an approval, with you (repository admin) allowed to bypass it. Your own
pull requests keep working as now; the App's need your approval.

```sh
gh api -X POST repos/antodoms/homelab/rulesets --input - <<'EOF'
{
  "name": "main: review before merge",
  "target": "branch",
  "enforcement": "active",
  "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
  "rules": [
    {"type": "deletion"},
    {"type": "non_fast_forward"},
    {"type": "pull_request", "parameters": {
      "required_approving_review_count": 1,
      "dismiss_stale_reviews_on_push": true,
      "require_code_owner_review": false,
      "require_last_push_approval": true,
      "required_review_thread_resolution": false
    }}
  ],
  "bypass_actors": [
    {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}
  ]
}
EOF
```

Or in the browser: repo **Settings** > **Rules** > **Rulesets** > **New
branch ruleset**: target **Default branch**, **Enforcement: Active**,
**Bypass list: Repository admin (Always allow)**, tick **Restrict
deletions**, **Block force pushes** and **Require a pull request before
merging** with 1 required approval.

What this does to merging:

- **The chat's pull requests**: you approve them in **Files changed** >
  **Review changes** > **Approve**, then merge. The App can't approve its
  own pull request and can't bypass.
- **Your own pull requests** (including the ones Claude opens for you): you
  can't approve your own, so GitHub shows **Merge without waiting for
  requirements to be met (bypass rules)**; tick it and merge as before.
- Don't add `main` to the old `main-rule`: it also blocks every update of
  the branch, merges included.

### 4. Check

```sh
kubectl -n librechat logs deploy/librechat -c github | head -3
kubectl -n librechat logs deploy/librechat -c sandbox | grep "sandbox MCP"
```

The first should say `app=True reviewer=antodoms`, the second `github=True`.
Then, in a **new chat without files**, ask the homelab assistant "read the
README of the homelab repo", approve the card, and then "open a pull request
that fixes a typo in docs/sandbox.md".

## Turning it off

- Stop pull requests only: remove `librechat.github` from SOPS, or uninstall
  the App on GitHub (**Settings** > **Applications**). Reading keeps working.
- Everything: `sandbox.github.enable: false` in
  `addons/librechat/values.yaml`.
- If the key could have leaked: on the App's page, delete the key under
  **Private keys** (that is immediate) and generate a new one.
