"""Homelab chat sandbox: the MCP server LibreChat calls. Runs as a sidecar in
the LibreChat pod (addons/librechat); docs/sandbox.md.

  * run_code: the model's own Python or bash, run here in a child process
    with NO network at all (seccomp refuses every socket), in a folder kept
    for the chat, with the user's uploads linked in under uploads/.
  * web_search, fetch_urls, pip_install: the only ways anything leaves the
    home. LibreChat asks the user to approve each call first (toolApproval
    in librechat.yaml), showing exactly what will be sent: the search
    words, the addresses, the package names. The fetcher (namespace
    sandbox) then does it, and it can only reach the public internet.
    What comes back is saved into the chat's folder. In chats that hold
    the user's files these three are refused outright.

Files the code saves in output/ reach the user: pictures inline in the
chat, every file as a download link (/sandbox-files/..., home network
only, random 128-bit link, kept a day).

Listens on 127.0.0.1:8000 for MCP (only LibreChat, in the same pod, can
reach it) and on :8001 for the download links only.
"""

import base64
import json
import mimetypes
import os
import re
import secrets
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import workspace as W

FILES_DIR = os.environ.get("SANDBOX_FILES_DIR", "/librechat-files")
WORK_DIR = os.environ.get("SANDBOX_WORK_DIR", "/work")
FETCHER_URL = os.environ.get("SANDBOX_FETCHER_URL", "").rstrip("/")
SEARXNG_URL = os.environ.get("SANDBOX_SEARXNG_URL", "").rstrip("/")
PUBLIC_URL = os.environ.get("SANDBOX_PUBLIC_URL", "https://ai.homelab.home/sandbox-files").rstrip("/")
MONGO_URI = os.environ.get("MONGO_URI", "")
# An upload this recent makes a chat private even before LibreChat has
# recorded which chat it belongs to.
RECENT_UPLOAD_SECONDS = int(os.environ.get("SANDBOX_RECENT_UPLOAD_MINUTES", "15")) * 60
DOWNLOAD_SECONDS = 24 * 3600
BATCH_GAP = 10 * 60
MAX_INLINE_IMAGES = 4
MAX_INLINE_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_LINKS = 200

USER_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CONV_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
TOKEN = re.compile(r"^[0-9a-f]{32}$")

PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]

INSTRUCTIONS = """You can run code. Don't tell the user to use another app or website: do the task yourself with run_code, read the output, fix errors and run again until it works.
- run_code has no internet. Files stay between calls in the same chat. The user's attached files are in uploads/latest/ (just attached) and uploads/all/ (recent). They are read-only.
- Save results for the user in output/: pictures show in the chat, every file gets a download link. Put the links in your answer.
- Python 3 has numpy, pandas, scipy, matplotlib, pillow (with HEIC), opencv, scikit-image, openpyxl, xlsxwriter, python-docx, python-pptx, reportlab, pypdf, pdfplumber, qrcode, bs4, lxml. Shell has magick, ffmpeg, pdftotext, qpdf, exiftool, tesseract, pandoc, jq, sqlite3, zip. Fonts: DejaVu, Liberation, Noto, Noto Color Emoji.
- Only if the task needs the internet: web_search, fetch_urls (saves pages/files into web/) and pip_install. The user must approve each call, so ask for everything you need in one call, and never include personal details. They are not available in chats with the user's files.
- Print short results. Keep code simple."""

TOOLS = [
    {
        "name": "run_code",
        "description": (
            "Run Python 3 or bash in this chat's folder (no internet) and get the printed output and errors back. "
            "Attached files: uploads/latest/ and uploads/all/. Save results in output/ (pictures are shown, "
            "every file gets a download link). Files stay for later calls. If it fails, fix the code and run it again."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "language": {"type": "string", "enum": ["python", "bash"], "description": "Default python."},
                "code": {"type": "string", "description": "The complete script to run."},
            },
            "required": ["code"],
        },
    },
    {
        "name": "web_search",
        "description": "Search the web. The user approves the exact search words first. Not in chats with the user's files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search words only. No personal details."},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "fetch_urls",
        "description": (
            "Download up to 10 public web addresses (pages or files) into web/ in this chat's folder and get the "
            "pages' text back. Only the addresses are sent; the user approves them first. Redirects to another "
            "site are not followed. Not in chats with the user's files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 10},
            },
            "required": ["urls"],
        },
    },
    {
        "name": "pip_install",
        "description": (
            "Install extra Python packages from PyPI for run_code in this chat. Only the package names are sent; "
            "the user approves them first. Not in chats with the user's files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "packages": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20,
                             "description": "Names, optionally with a version, e.g. [\"fpdf2\", \"qrcode==8.3.1\"]"},
            },
            "required": ["packages"],
        },
    },
]

WS = W.Workspaces(WORK_DIR)
DOWNLOADS = os.path.join(WORK_DIR, "downloads")
JOB = threading.Semaphore(1)
PRIVATE_KEYS = set()
_mongo = None


class ToolError(Exception):
    pass


# --- which chats are private ------------------------------------------------


def mongo_files():
    global _mongo
    if _mongo is None:
        from pymongo import MongoClient

        _mongo = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000, appname="sandbox")
    return _mongo.get_default_database()["files"]


def recent_upload(user_id):
    newest = 0
    for sub in ("images", "uploads"):
        try:
            for e in os.scandir(os.path.join(FILES_DIR, sub, user_id)):
                if "__" in e.name:
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
        except FileNotFoundError:
            pass
    return time.time() - newest < RECENT_UPLOAD_SECONDS


def is_private(user_id, conv_id, key):
    """True when the chat holds (or may hold) the user's files. Fails closed."""
    if key in PRIVATE_KEYS:
        return True
    private = False
    if recent_upload(user_id):
        private = True
    elif conv_id:
        try:
            from bson import ObjectId

            query = {"conversationId": conv_id}
            if ObjectId.is_valid(user_id):
                query["user"] = ObjectId(user_id)
            private = mongo_files().find_one(query, {"_id": 1}) is not None
        except Exception as e:  # noqa: BLE001 - can't tell, so private
            W.log("privacy check failed, treating the chat as private: %r" % e)
            return True
    if private:
        PRIVATE_KEYS.add(key)
    return private


# --- uploads ------------------------------------------------------------------


def user_uploads(user_id):
    """The user's uploaded files, newest first: [(path, mtime, original name)]."""
    found = []
    for sub in ("images", "uploads"):
        folder = os.path.join(FILES_DIR, sub, user_id)
        try:
            entries = list(os.scandir(folder))
        except FileNotFoundError:
            continue
        for e in entries:
            # LibreChat saves them as <file_id>__<original name>; the rest
            # (avatars) is skipped.
            if "__" not in e.name or not e.is_file(follow_symlinks=False):
                continue
            found.append((e.path, e.stat(follow_symlinks=False).st_mtime, e.name.split("__", 1)[1]))
    found.sort(key=lambda f: f[1], reverse=True)
    return found[:MAX_UPLOAD_LINKS]


def link_uploads(ws, user_id):
    """uploads/latest (the newest batch) and uploads/all, as read-only links."""
    top = os.path.join(ws, "uploads")
    shutil.rmtree(top, ignore_errors=True)
    files = user_uploads(user_id)
    batch = files[:1]
    for f in files[1:]:
        if batch[-1][1] - f[1] > BATCH_GAP:
            break
        batch.append(f)
    for sub, items in (("latest", list(reversed(batch))), ("all", files)):
        d = os.path.join(top, sub)
        os.makedirs(d)
        used = set()
        for path, _, name in items:
            name = re.sub(r"[/\x00]", "_", name) or "file"
            base, ext = os.path.splitext(name)
            n, final = 2, name
            while final in used:
                final = "%s_%d%s" % (base, n, ext)
                n += 1
            used.add(final)
            os.symlink(path, os.path.join(d, final))
    return [n for _, _, n in reversed(batch)]


# --- downloads ----------------------------------------------------------------


def publish(src_path=None, name=None, data=None):
    token = secrets.token_hex(16)
    d = os.path.join(DOWNLOADS, token)
    os.makedirs(d)
    name = os.path.basename(name or src_path) or "file"
    dst = os.path.join(d, name)
    if data is not None:
        with open(dst, "wb") as fh:
            fh.write(data)
    else:
        shutil.copyfile(src_path, dst)
    return "%s/%s/%s" % (PUBLIC_URL, token, urllib.parse.quote(name))


def downloads_cleanup():
    while True:
        time.sleep(600)
        now = time.time()
        for entry in os.listdir(DOWNLOADS):
            p = os.path.join(DOWNLOADS, entry)
            if now - os.stat(p).st_mtime > DOWNLOAD_SECONDS:
                shutil.rmtree(p, ignore_errors=True)


def present_outputs(items):
    """items: [(relative path, bytes)]. Returns MCP content + note lines."""
    content, notes = [], []
    shown = 0
    for rel, data in items:
        url = publish(name=os.path.basename(rel), data=data)
        line = "output/%s (%s): %s" % (rel, W.human(len(data)), url)
        if rel.lower().endswith(W.IMAGE_EXT) and len(data) <= MAX_INLINE_BYTES and shown < MAX_INLINE_IMAGES:
            mime = mimetypes.guess_type(rel)[0] or "image/png"
            content.append({"type": "image", "data": base64.b64encode(data).decode(), "mimeType": mime})
            shown += 1
            line += " (shown in the chat)"
        notes.append(line)
    return content, notes


# --- tools --------------------------------------------------------------------


def fetcher(path, body, timeout=330):
    if not FETCHER_URL:
        raise ToolError("Internet access isn't set up.")
    req = urllib.request.Request(FETCHER_URL + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            raise ToolError(json.loads(e.read()).get("error", str(e)))
        except ValueError:
            raise ToolError(str(e))


def refuse_if_private(ctx):
    if is_private(ctx["user"], ctx["conv"], ctx["key"]):
        raise ToolError(
            "No internet in this chat: it has the user's files, and they stay at home. "
            "Do it offline with run_code, or the user can start a new chat without files for the web part."
        )


def tool_run_code(ctx, args):
    code = args.get("code")
    language = args.get("language") or "python"
    if not isinstance(code, str) or not code.strip():
        raise ToolError("No code given.")
    if len(code) > 200_000:
        raise ToolError("The script is too long.")
    if language not in ("python", "bash"):
        raise ToolError("language must be python or bash.")
    ws, _ = WS.open(ctx["key"])
    head = []
    if is_private(ctx["user"], ctx["conv"], ctx["key"]):
        latest = link_uploads(ws, ctx["user"])
        if latest:
            head.append("uploads/latest/: " + ", ".join(latest))
    else:
        # Chats without the user's files don't get them: those chats may
        # use the (approved) web tools.
        shutil.rmtree(os.path.join(ws, "uploads"), ignore_errors=True)
    rc, timed_out, output, changed = W.run(ws, language, code, "offline")
    items = []
    for rel in changed:
        with open(os.path.join(ws, "output", rel), "rb") as fh:
            items.append((rel, fh.read()))
    content, notes = present_outputs(items)
    status = "timed out after %d s" % W.WALL_SECONDS if timed_out else "exit code %s" % rc
    text = head + ["Finished: %s." % status]
    if notes:
        text.append("New or changed files (give the user these links):")
        text += notes
    text.append("Output:\n" + (output.strip() or "(nothing printed)"))
    if rc != 0 or timed_out:
        text.append("It failed: fix the code and call run_code again.")
    listing = W.files_listing(ws)
    if listing:
        text.append("Folder: " + "; ".join(listing))
    return content + [{"type": "text", "text": "\n".join(text)}], bool(rc != 0 or timed_out)


def tool_web_search(ctx, args):
    refuse_if_private(ctx)
    query = str(args.get("query") or "").strip()[:300]
    if not query:
        raise ToolError("No query.")
    if not SEARXNG_URL:
        raise ToolError("Search isn't set up.")
    n = max(1, min(int(args.get("max_results") or 5), 10))
    url = SEARXNG_URL + "/search?" + urllib.parse.urlencode({"q": query, "format": "json", "safesearch": "1"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=20) as r:
        data = json.loads(r.read())
    lines = []
    for i, res in enumerate(data.get("results", [])[:n], 1):
        snippet = " ".join((res.get("content") or "").split())[:300]
        lines.append("%d. %s\n   %s\n   %s" % (i, res.get("title", ""), res.get("url", ""), snippet))
    return [{"type": "text", "text": "\n".join(lines) or "No results."}], False


# Pages are turned into text inside the offline sandbox, not in this process.
EXTRACT = r'''
import json, sys
from bs4 import BeautifulSoup
for path in json.load(open(".extract.json")):
    raw = open(path, "rb").read()
    print("=== " + path)
    if path.endswith(".html"):
        soup = BeautifulSoup(raw, "lxml")
        for t in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
            t.decompose()
        text = "\n".join(l.strip() for l in soup.get_text("\n").splitlines() if l.strip())
    else:
        text = raw.decode("utf-8", "replace")
    print(text[:%d])
'''


def ext_for(ctype, url):
    ctype = (ctype or "").split(";")[0].strip().lower()
    if ctype == "text/html":
        return ".html"
    guess = mimetypes.guess_extension(ctype) if ctype else None
    if guess:
        return guess
    return os.path.splitext(urllib.parse.urlparse(url).path)[1][:10] or ".bin"


def tool_fetch_urls(ctx, args):
    refuse_if_private(ctx)
    urls = args.get("urls")
    if isinstance(urls, str):
        urls = [urls]
    if not isinstance(urls, list) or not urls or len(urls) > 10:
        raise ToolError("Give 1-10 addresses in urls.")
    for u in urls:
        if not isinstance(u, str) or not re.match(r"^https?://[^\s]+$", u) or len(u) > 2000:
            raise ToolError("Not a full http(s) address: %r" % (u,))
    r = fetcher("/fetch", {"urls": urls})
    ws, _ = WS.open(ctx["key"])
    webdir = os.path.join(ws, "web")
    os.makedirs(webdir, exist_ok=True)
    lines, texty = [], []
    for i, res in enumerate(r.get("results", []), 1):
        if "error" in res:
            lines.append("%s: not downloaded (%s)" % (res["url"], res["error"]))
            continue
        host = re.sub(r"[^A-Za-z0-9.-]", "_", urllib.parse.urlparse(res["final_url"]).hostname or "site")
        name = "%02d_%s%s" % (len(os.listdir(webdir)) + 1, host, ext_for(res["content_type"], res["final_url"]))
        with open(os.path.join(webdir, name), "wb") as fh:
            fh.write(base64.b64decode(res["b64"]))
        lines.append("%s: HTTP %s, %s, saved as web/%s" % (res["url"], res["status"], W.human(res["size"]), name))
        if name.endswith((".html", ".txt", ".json", ".csv", ".xml", ".md")):
            texty.append("web/" + name)
    if texty:
        with open(os.path.join(ws, ".extract.json"), "w") as fh:
            json.dump(texty, fh)
        rc, _, output, _ = W.run(ws, "python", EXTRACT % (4000 // len(texty)), "offline")
        lines.append(output)
    return [{"type": "text", "text": "\n".join(lines)}], False


def tool_pip_install(ctx, args):
    refuse_if_private(ctx)
    pkgs = args.get("packages")
    if isinstance(pkgs, str):
        pkgs = pkgs.replace(",", " ").split()
    r = fetcher("/pip", {"packages": pkgs})
    if r.get("exit_code") != 0 or not r.get("wheels"):
        raise ToolError("Download failed:\n" + r.get("output", ""))
    ws, _ = WS.open(ctx["key"])
    wheels = os.path.join(ws, ".wheels")
    os.makedirs(wheels, exist_ok=True)
    for w in r["wheels"]:
        name = os.path.basename(w["name"])
        with open(os.path.join(wheels, name), "wb") as fh:
            fh.write(base64.b64decode(w["b64"]))
    # Installed offline, from the downloaded wheels only.
    code = "pip install --user --no-index --find-links .wheels --no-warn-script-location " + " ".join(
        "'%s'" % p for p in pkgs)
    rc, timed_out, output, _ = W.run(ws, "bash", code, "offline")
    return [{"type": "text", "text": ("Installed." if rc == 0 else "Install failed.") + "\n" + output}], rc != 0


HANDLERS = {
    "run_code": tool_run_code,
    "web_search": tool_web_search,
    "fetch_urls": tool_fetch_urls,
    "pip_install": tool_pip_install,
}


def call_tool(ctx, params):
    name = params.get("name")
    args = params.get("arguments") or {}
    handler = HANDLERS.get(name)
    if not handler:
        return {"content": [{"type": "text", "text": "Unknown tool %s" % name}], "isError": True}
    if not USER_ID.match(ctx["user"] or ""):
        return {"content": [{"type": "text", "text": "No user id from the chat."}], "isError": True}
    if not JOB.acquire(timeout=W.WALL_SECONDS):
        return {"content": [{"type": "text", "text": "Busy with another job; try again."}], "isError": True}
    start = time.time()
    try:
        content, is_error = handler(ctx, args)
    except ToolError as e:
        content, is_error = [{"type": "text", "text": str(e)}], True
    except Exception as e:  # noqa: BLE001 - report, don't crash
        W.log("tool %s crashed: %r" % (name, e))
        content, is_error = [{"type": "text", "text": "Tool error: %s" % e}], True
    finally:
        JOB.release()
    W.log("tool %s done in %.1fs error=%s" % (name, time.time() - start, is_error))
    return {"content": content, "isError": is_error}


# --- MCP over HTTP (JSON answers, no SSE stream) --------------------------------


def handle_rpc(msg, ctx):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in msg:
        return None
    method, rid, params = msg.get("method"), msg["id"], msg.get("params") or {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[1],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "homelab-sandbox", "version": "0.2.0"},
            "instructions": INSTRUCTIONS,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        result = call_tool(ctx, params)
    else:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Method not found: %s" % method}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


class MCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body=None, headers=None):
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, {"ok": True})
        self._send(405, headers={"Allow": "POST"})

    def do_DELETE(self):
        self._send(200)

    def do_POST(self):
        if self.path.split("?")[0] != "/mcp":
            return self._send(404)
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 2_000_000:
            return self._send(400)
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            return self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
        user = (self.headers.get("X-User-Id") or "").strip()
        conv = (self.headers.get("X-Conversation-Id") or "").strip()
        conv = conv if CONV_ID.match(conv) and conv != "new" else ""
        ctx = {"user": user, "conv": conv, "key": W.workspace_key(user, conv or "no-chat")}
        headers = {}
        batch = body if isinstance(body, list) else [body]
        if any(isinstance(m, dict) and m.get("method") == "initialize" for m in batch):
            headers["Mcp-Session-Id"] = uuid.uuid4().hex
        replies = [r for r in (handle_rpc(m, ctx) for m in batch) if r is not None]
        if not replies:
            return self._send(202, headers=headers)
        self._send(200, replies if isinstance(body, list) else replies[0], headers)


class DownloadHandler(BaseHTTPRequestHandler):
    """Serves /sandbox-files/<token>/<name> and nothing else."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _fail(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path == "/healthz":
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        parts = urllib.parse.urlparse(self.path).path.split("/")
        # ["", "sandbox-files", token, name]
        if len(parts) != 4 or parts[1] != "sandbox-files" or not TOKEN.match(parts[2]):
            return self._fail(404)
        d = os.path.join(DOWNLOADS, parts[2])
        name = urllib.parse.unquote(parts[3])
        try:
            if name not in os.listdir(d):
                return self._fail(404)
        except FileNotFoundError:
            return self._fail(404)
        p = os.path.join(d, name)
        size = os.path.getsize(p)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        inline = ctype in ("image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf", "text/plain")
        self.send_response(200)
        self.send_header("Content-Type", ctype if inline else "application/octet-stream")
        self.send_header("Content-Length", str(size))
        disp = "inline" if inline else "attachment"
        self.send_header("Content-Disposition", "%s; filename*=UTF-8''%s" % (disp, urllib.parse.quote(name)))
        # A file a script made must never run as a page on the chat's site.
        self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, max-age=3600")
        self.end_headers()
        with open(p, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def main():
    # Same user as the sandboxed runs: not dumpable means they can't read
    # this process's memory or /proc/<pid>/environ (which holds MONGO_URI).
    import ctypes

    ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE = 0
    shutil.rmtree(DOWNLOADS, ignore_errors=True)
    os.makedirs(DOWNLOADS)
    threading.Thread(target=downloads_cleanup, daemon=True).start()
    dl = Server(("0.0.0.0", int(os.environ.get("SANDBOX_DOWNLOAD_PORT", "8001"))), DownloadHandler)
    threading.Thread(target=dl.serve_forever, daemon=True).start()
    W.log("sandbox MCP on 127.0.0.1:8000, downloads on :8001, fetcher=%s search=%s" % (bool(FETCHER_URL), bool(SEARXNG_URL)))
    Server(("127.0.0.1", int(os.environ.get("SANDBOX_PORT", "8000"))), MCPHandler).serve_forever()


if __name__ == "__main__":
    main()
