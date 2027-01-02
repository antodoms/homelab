# Code sandbox for the homelab chat

The homelab chat (LibreChat at https://ai.homelab.home, models on the
shared llama.cpp) can do tasks itself instead of pointing you to an app:
the model writes Python or bash, runs it, reads the output and errors,
fixes its code and runs it again, then gives you the files.

Pick **Homelab assistant (9B)** (the default for new chats), **Homelab
assistant (4B, quicker)**, **Homelab assistant (gpt-oss 20B, text only)** or
**Homelab assistant (Qwen4 35B, smartest)** under llama.cpp. gpt-oss can't
see photos (it works on them only through code), but may write better
scripts. Qwen4 is the smartest and reads photos, but is slower. The plain models have no tools.

Examples: "make a collage of these 10 photos for my WhatsApp status",
"turn this PDF into a spreadsheet", "resize these to 1080 px and zip them",
"make a QR code for my Wi-Fi".

## Parts

| Part | Where | Network |
|---|---|---|
| MCP server + code runner (`mcp_server.py`) | sidecar `sandbox` in the LibreChat pod (`addons/librechat`) | MCP on 127.0.0.1 only; the model's code has **none** |
| Fetcher (`online_server.py`) | namespace `sandbox` (`addons/sandbox`) | public internet only |
| SearXNG search | namespace `sandbox` | asks public search engines |
| GitHub helper (`github_server.py`) | sidecar `github` in the LibreChat pod | GitHub API only, on 127.0.0.1 (docs/homelab-chat-github.md) |
| Toolbox image | `images/homelab-sandbox`, built by `.github/workflows/sandbox-image.yaml` to `ghcr.io/antodoms/homelab-sandbox` | |

### Tools the model gets

| Tool | What it does | Your OK needed |
|---|---|---|
| `run_code` | Runs Python 3 or bash in the chat's folder, **offline** | No |
| `web_search` | Searches through SearXNG | Yes, every time |
| `fetch_urls` | Downloads up to 10 public addresses into `web/` and returns the pages' text | Yes, every time |
| `pip_install` | Downloads packages from PyPI, installs them offline for this chat | Yes, every time |
| `github_read` | Reads this repo (files, folders, the list of all files) into `repo/` | Yes, every time |
| `github_pull_request` | Proposes a change to this repo as a new pull request (docs/homelab-chat-github.md) | Yes, every time; you merge on GitHub |

The chat's folder keeps its files between steps for a day (and until the
pod restarts): `uploads/latest/` (files just attached), `uploads/all/`
(every file of this chat), `output/` (results), `web/` (downloads).

Results: pictures in `output/` show in the chat; every file in `output/`
also gets a download link, `https://ai.homelab.home/sandbox-files/<random>/<name>`
(home network only, unguessable, kept a day). Links are served with
`Content-Security-Policy: sandbox` so a file can't run as a page on the
chat's site.

Preinstalled (the offline side can't download): numpy, pandas, scipy,
sympy, matplotlib, seaborn, pillow + HEIC, opencv, scikit-image, imageio,
qrcode, openpyxl, xlsxwriter, python-docx, python-pptx, reportlab, pypdf,
pdfplumber, bs4, lxml, pyyaml, jinja2, markdown; ImageMagick, ffmpeg,
poppler (pdftotext), qpdf, exiftool, tesseract (English OCR), pandoc, jq,
sqlite3, zip/7z; DejaVu, Liberation, Noto and Noto Color Emoji fonts.

## Privacy rules and how they're enforced

1. **The model's code never has network access.** Each run is a child
   process that installs a seccomp filter before the code starts: `socket`,
   `connect`, `bind`, `socketpair`, `io_uring`, `ptrace`, namespaces, mounts,
   BPF and keyrings are refused, for it and everything it starts. It also
   gets memory (2 GB), CPU (120 s), wall time (150 s), file size and process
   limits, a minimal environment and no secrets. This doesn't rely on
   Cilium (the cluster's NetworkPolicies aren't enforced yet).
2. **Nothing leaves the home without your OK.** The only ways out are
   `web_search`, `fetch_urls`, `pip_install` and the two GitHub tools. LibreChat's tool approval
   (`endpoints.agents.toolApproval` in `librechat.yaml`) pauses each call
   and shows a card with the exact arguments: the search words, the
   addresses, the package names. You can approve, edit or reject. This is
   enforced by LibreChat, not by the model, and "always allow" is off, so
   every call asks. What is sent is only that: searches send the words,
   fetches send a plain GET of the address (no body, no cookies), pip sends
   package names to PyPI.
3. **Chats with your files get no internet tools at all**, even with
   approval: it's hard to show on a card what a script did with a photo.
   A chat counts as having your files when one of its messages (or the
   conversation's file list) in LibreChat's database carries a file, or
   when you uploaded anything in the last 15 minutes (so a first message
   with photos is covered before LibreChat records the chat). If the
   database can't be asked, the chat counts as having files. Once a chat counts, it stays that way. Other chats don't get
   `uploads/`.
4. **The internet side can't reach home.** The fetcher runs no model
   code. Its init container blocks, with iptables in the pod's own
   network namespace, all private ranges (home network, pods, services,
   nodes, the Kubernetes API, link-local/metadata, CGNAT) and all IPv6,
   except DNS to the cluster DNS server. Redirects are followed only within
   the approved site; a redirect elsewhere comes back as a new address to
   approve. pip takes wheels only (no package code runs while
   downloading) and only plain package names are accepted.
5. **No cluster access.** Neither pod has a service account token; the
   fetcher and SearXNG have no secrets or volumes. The sidecar reads Mongo
   (to see which chats have files) with LibreChat's connection string,
   which its sandboxed runs can't read (the server isn't dumpable, and runs
   get a clean environment).

### What this does not cover

- **What you approve.** If the model puts something personal in a search
  or an address and you approve it, it goes out. Read the card.
- **Search engines see the searches.** SearXNG passes the words to public
  engines (Google, Bing, DuckDuckGo, Brave, Wikipedia and others) from the
  home's internet address; it hides which person asked, not the words.
  Fetched sites see the home's address and the URL.
- **Personal details typed into a chat without files** count as a chat
  without files: nothing stops you approving a search that contains them.
- **Read access inside the sidecar.** A run can read any file on LibreChat's
  uploads volume if it goes looking (the folder links are a convenience,
  not a wall): with more than one user, a user's code could read another
  user's files. Nothing it reads can leave except through an approved call.
- **Memory.** If cross-chat memory is turned on, remembered details are sent
  to the model with every chat, including chats without files.

## Setup

1. The image is public on GHCR (it inherits the repo's visibility); if a
   pull ever fails with 401/403, set the `homelab-sandbox` package to
   public under its Package settings. Without it LibreChat can't start.
2. Sync `librechat` and `sandbox` in ArgoCD.
3. Check:

   ```sh
   kubectl -n librechat logs deploy/librechat -c sandbox | tail
   kubectl -n sandbox logs deploy/sandbox-fetcher -c block-private-networks
   kubectl -n sandbox get pods
   ```

   The first shows `sandbox MCP on 127.0.0.1:8000 ... fetcher=True
   search=True`; the second lists the REJECT rules.

### When the photos don't show up

Every `run_code` call logs one line in the sidecar, with counts only (no
names or ids):

```
kubectl -n librechat logs deploy/librechat -c sandbox | grep uploads:
```

`uploads: chat_id=yes private=True (chat has files) found=10 ids=10 records=10`
is the good case. `ids=0` means the chat's messages list no files (or the
chat id didn't arrive); `missing=` counts files the database lists but the
volume doesn't have; `unreadable=` counts permission errors; `db_error=`
names a database failure. When a script reads `uploads/` and nothing is
there, `run_code` stops at once and tells the model to ask for the files
again, instead of letting it search other folders.

## Changing it

- Toolbox or server code: edit `images/homelab-sandbox`, bump `VERSION`,
  and set the same tag in `addons/librechat/values.yaml` and
  `addons/sandbox/values.yaml`. The workflow pushes `<VERSION>` and
  `sha-<commit>` and smoke-tests the offline/online socket rule.
- Turn off: `sandbox.enable: false` in `addons/librechat/values.yaml`, and
  `sandbox.enable: false` in `chart/values.yaml`.
- Options not enabled (decide before turning on): internet tools in chats
  with files (with approval); "always allow" per chat; access to the home
  network or cluster from the fetcher.

## How far the models can be relied on

Not yet measured on the real GPU. What to expect:

- The tool output is kept short and errors come back as a trimmed traceback
  with "fix the code and call run_code again", which small models handle
  well for simple slips (wrong folder, a non-image file in a photo list,
  a missing import).
- `qwen3.5-9b` is the better coder but has 16k tokens of context. Attached
  photos cost ~1024 tokens each in every message, so 10 photos leave little
  room for several rounds of code and output. For photo-heavy tasks with
  retries, the 4B (32k) may get further despite weaker code.
- Expect the 9B to manage a collage, resizing, format conversion, a simple
  PDF or spreadsheet in one to three tries, and to struggle with long
  multi-file programs. LibreChat allows 50 steps per answer.
