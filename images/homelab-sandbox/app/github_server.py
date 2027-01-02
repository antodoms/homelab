"""GitHub helper for the homelab chat: reads the homelab repo and opens pull
requests on it as a GitHub App. Runs as its own sidecar (`github`) in the
LibreChat pod (addons/librechat), on 127.0.0.1:8002; docs/homelab-chat-github.md.

Only the sandbox's MCP server calls it, for tool calls the user approved in
the chat (LibreChat toolApproval), and only for chats without the user's
files. The model's code can't reach it (its runs have no sockets at all)
and can't read the App's key (it is mounted in this container only).

  POST /read {"paths": [...], "tree": bool}   files or folder listings from main
  POST /pr   {"title", "body", "files": [{"path", "content"}], "delete": [...]}
             a new branch homelab-chat/<name>-<random> off main, one commit,
             one pull request, review asked from GITHUB_REVIEWER
  GET  /healthz

It never pushes to main, never merges and never edits an existing branch.
GitHub itself stops the App changing .github/workflows (no Workflows
permission) and a ruleset on main stops it merging without Anto's review.
Reading works without the App too (anonymously, 60 requests an hour).
"""

import base64
import calendar
import json
import os
import re
import secrets
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import requests

PORT = int(os.environ.get("GITHUB_PORT", "8002"))
REPO = os.environ.get("GITHUB_REPO", "antodoms/homelab")
BASE = os.environ.get("GITHUB_BASE_BRANCH", "main")
API = "https://api.github.com"
APP_ID = os.environ.get("GITHUB_APP_ID", "").strip()
INSTALLATION_ID = os.environ.get("GITHUB_APP_INSTALLATION_ID", "").strip()
KEY_FILE = os.environ.get("GITHUB_APP_KEY_FILE", "/github-app/private-key.pem")
REVIEWER = os.environ.get("GITHUB_REVIEWER", "").strip()
BRANCH_PREFIX = "homelab-chat/"

MAX_READ_PATHS = 20
MAX_FILE_TEXT = 200_000
MAX_PR_FILES = 30
MAX_PR_BYTES = 1_000_000

# Paths the chat may not change. .github/ would run code with the repo's
# tokens (GitHub refuses workflow edits anyway); SOPS files would be
# written in plain text.
BLOCKED_PATHS = re.compile(r"(^|/)\.git(/|$)|^\.github/|(^|/)secrets/|\.enc\.(ya?ml|json)$|\.sops\.|(^|/)\.sops\.yaml$")
SAFE_PATH = re.compile(r"^[A-Za-z0-9._@+-][A-Za-z0-9._@+/-]{0,300}$")

# The repo is public: no home addresses (Anto's rule) and nothing that looks
# like a key. A private IPv4 address is refused unless it is a range (x/nn).
PRIVATE_IP = re.compile(
    r"(?<![\d.])(10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})"
    r"(?![\d.]*/\d)(?![\d.])"
)
SECRET_LIKE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AGE-SECRET-KEY-1|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}|"
    r"\bAKIA[0-9A-Z]{16}\b|\bsk-[A-Za-z0-9_-]{30,}|\bxox[abp]-[A-Za-z0-9-]{20,}"
)

_token = {"value": "", "expires": 0.0}
_token_lock = threading.Lock()
JOB = threading.Semaphore(1)


class Refused(Exception):
    pass


def log(msg):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), msg, flush=True)


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_configured():
    return bool(APP_ID) and os.path.isfile(KEY_FILE)


def app_jwt():
    """A 9-minute JWT for the App, signed RS256 with openssl (no extra libs)."""
    now = int(time.time())
    head = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    body = b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": APP_ID}).encode())
    signing = ("%s.%s" % (head, body)).encode()
    p = subprocess.run(["openssl", "dgst", "-sha256", "-sign", KEY_FILE], input=signing,
                       capture_output=True, timeout=10)
    if p.returncode != 0:
        raise Refused("The GitHub App key can't be read (openssl: %s)." % p.stderr.decode()[:200])
    return "%s.%s" % (signing.decode(), b64url(p.stdout))


def session():
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                      "User-Agent": "homelab-chat"})
    return s


def call(s, method, path, token=None, body=None, ok=(200, 201)):
    headers = {"Authorization": "Bearer " + token} if token else {}
    r = s.request(method, API + path, headers=headers, json=body, timeout=30)
    if r.status_code not in ok:
        try:
            msg = r.json().get("message", "")
        except ValueError:
            msg = r.text[:200]
        raise Refused("GitHub said %s for %s %s: %s" % (r.status_code, method, path.split("?")[0], msg))
    return r.json() if r.content else {}


def install_token(s):
    """An installation token for this repo only, with contents + pull requests write."""
    with _token_lock:
        if _token["value"] and _token["expires"] - time.time() > 300:
            return _token["value"]
        jwt = app_jwt()
        inst = INSTALLATION_ID or str(call(s, "GET", "/repos/%s/installation" % REPO, jwt)["id"])
        r = call(s, "POST", "/app/installations/%s/access_tokens" % inst, jwt, {
            "repositories": [REPO.split("/", 1)[1]],
            "permissions": {"contents": "write", "pull_requests": "write"},
        })
        _token["value"] = r["token"]
        _token["expires"] = calendar.timegm(time.strptime(r["expires_at"], "%Y-%m-%dT%H:%M:%SZ"))
        return _token["value"]


def check_path(path):
    if not isinstance(path, str):
        raise Refused("A path must be text.")
    path = path.strip().strip("/")
    if not SAFE_PATH.match(path) or any(part in ("", ".", "..") for part in path.split("/")):
        raise Refused("Not a plain path in the repo: %r" % path)
    return path


def check_text(label, text):
    m = PRIVATE_IP.search(text)
    if m:
        raise Refused("%s has a home network address (%s). The repo is public: use a name or a SOPS value instead."
                      % (label, m.group(0)))
    if SECRET_LIKE.search(text):
        raise Refused("%s looks like it holds a key or token. Secrets go in SOPS, not in the repo." % label)


# --- reading ------------------------------------------------------------------


def do_read(body):
    s = session()
    token = install_token(s) if app_configured() else None
    out = {"files": [], "ref": BASE}
    if body.get("tree"):
        t = call(s, "GET", "/repos/%s/git/trees/%s?recursive=1" % (REPO, quote(BASE)), token)
        out["tree"] = [e["path"] + ("/" if e["type"] == "tree" else "") for e in t.get("tree", [])]
        out["truncated"] = bool(t.get("truncated"))
    paths = body.get("paths") or []
    if isinstance(paths, str):
        paths = [paths]
    if not isinstance(paths, list) or len(paths) > MAX_READ_PATHS:
        raise Refused("Give at most %d paths." % MAX_READ_PATHS)
    for raw in paths:
        path = "" if raw in ("", "/", ".") else check_path(raw)
        entry = {"path": path or "/"}
        try:
            where = "/contents/" + quote(path) if path else "/contents"
            r = call(s, "GET", "/repos/%s%s?ref=%s" % (REPO, where, quote(BASE)), token)
        except Refused as e:
            entry["error"] = str(e)
            out["files"].append(entry)
            continue
        if isinstance(r, list):
            entry["listing"] = [x["name"] + ("/" if x["type"] == "dir" else "") for x in r]
        elif r.get("encoding") == "base64":
            data = base64.b64decode(r.get("content", ""))
            if b"\x00" in data[:8000]:
                entry["error"] = "binary file (%d bytes), not returned" % len(data)
            else:
                entry["text"] = data[:MAX_FILE_TEXT].decode("utf-8", "replace")
                entry["size"] = len(data)
        else:
            entry["error"] = "too large to read through the API (%s bytes)" % r.get("size")
        out["files"].append(entry)
    log("read %d path(s)%s" % (len(paths), " + tree" if body.get("tree") else ""))
    return out


# --- pull requests --------------------------------------------------------------


def slug(text):
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[:40] or "change"


def do_pr(body):
    if not app_configured():
        raise Refused("Pull requests aren't set up yet: the GitHub App's id and key are missing (docs/homelab-chat-github.md).")
    title = str(body.get("title") or "").strip()
    text = str(body.get("body") or "").strip()
    files = body.get("files") or []
    deletes = body.get("delete") or []
    if not title or len(title) > 200:
        raise Refused("Give a title of at most 200 characters.")
    if len(text) > 20_000:
        raise Refused("The description is too long.")
    if not isinstance(files, list) or not isinstance(deletes, list) or not (files or deletes):
        raise Refused("Give files to write and/or paths to delete.")
    if len(files) + len(deletes) > MAX_PR_FILES:
        raise Refused("At most %d files per pull request." % MAX_PR_FILES)
    check_text("The title", title)
    check_text("The description", text)
    changes, seen, total = [], set(), 0
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get("content"), str):
            raise Refused("Each file needs a path and its whole new content.")
        path = check_path(f.get("path"))
        content = f["content"]
        total += len(content.encode())
        changes.append((path, content))
    for d in deletes:
        changes.append((check_path(d), None))
    if total > MAX_PR_BYTES:
        raise Refused("The change is larger than 1 MB.")
    for path, content in changes:
        if path in seen:
            raise Refused("%s is listed twice." % path)
        seen.add(path)
        if BLOCKED_PATHS.search(path):
            raise Refused("%s can't be changed from the chat (workflows and secrets files are off limits)." % path)
        if content is not None:
            check_text(path, content)

    s = session()
    token = install_token(s)
    head = call(s, "GET", "/repos/%s/git/ref/heads/%s" % (REPO, quote(BASE)), token)["object"]["sha"]
    base_tree = call(s, "GET", "/repos/%s/git/commits/%s" % (REPO, head), token)["tree"]["sha"]
    existing = {e["path"]: e["mode"] for e in
                call(s, "GET", "/repos/%s/git/trees/%s?recursive=1" % (REPO, base_tree), token).get("tree", [])
                if e["type"] == "blob"}
    tree = []
    for path, content in changes:
        if content is None:
            if path not in existing:
                raise Refused("%s isn't in the repo, so it can't be deleted." % path)
            tree.append({"path": path, "mode": existing[path], "type": "blob", "sha": None})
        else:
            tree.append({"path": path, "mode": existing.get(path, "100644"), "type": "blob", "content": content})
    new_tree = call(s, "POST", "/repos/%s/git/trees" % REPO, token, {"base_tree": base_tree, "tree": tree})["sha"]
    if new_tree == base_tree:
        raise Refused("Nothing changes: the files already look like that on %s." % BASE)
    commit = call(s, "POST", "/repos/%s/git/commits" % REPO, token, {
        "message": title + "\n\nProposed in the homelab chat and approved there before it was sent.",
        "tree": new_tree, "parents": [head]})["sha"]
    branch = BRANCH_PREFIX + slug(str(body.get("branch") or title)) + "-" + secrets.token_hex(3)
    call(s, "POST", "/repos/%s/git/refs" % REPO, token, {"ref": "refs/heads/" + branch, "sha": commit})
    footer = ("\n\n---\n_Opened by the homelab chat (GitHub App) after approval in the chat. "
              "It can't merge: review and merge it yourself._")
    pr = call(s, "POST", "/repos/%s/pulls" % REPO, token, {
        "title": title, "head": branch, "base": BASE, "body": (text + footer).strip()})
    if REVIEWER:
        try:
            call(s, "POST", "/repos/%s/pulls/%d/requested_reviewers" % (REPO, pr["number"]), token,
                 {"reviewers": [REVIEWER]})
        except Refused as e:
            log("review request failed: %s" % e)
    log("opened PR #%d on %s with %d change(s)" % (pr["number"], branch, len(changes)))
    return {"number": pr["number"], "url": pr["html_url"], "branch": branch, "changes": len(changes)}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, {"ok": True, "app": app_configured()})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        routes = {"/read": do_read, "/pr": do_pr}
        if self.path not in routes:
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 2_000_000:
            return self._send(400, {"error": "bad length"})
        if not JOB.acquire(timeout=60):
            return self._send(503, {"error": "busy"})
        try:
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise Refused("Send a JSON object.")
            self._send(200, routes[self.path](body))
        except Refused as e:
            self._send(400, {"error": str(e)})
        except (ValueError, requests.RequestException) as e:
            self._send(502, {"error": "%s: %s" % (type(e).__name__, str(e)[:200])})
        finally:
            JOB.release()


class Server(ThreadingHTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    log("github helper on 127.0.0.1:%d repo=%s app=%s reviewer=%s" % (PORT, REPO, app_configured(), REVIEWER or "-"))
    Server(("127.0.0.1", PORT), Handler).serve_forever()
