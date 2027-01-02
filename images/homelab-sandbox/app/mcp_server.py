"""Homelab chat sandbox: the MCP server LibreChat calls. Runs as a sidecar in
the LibreChat pod (addons/librechat); docs/sandbox.md.

  * run_code: the model's own Python or bash, run here in a child process
    with NO network at all (seccomp refuses every socket), in a folder kept
    for the chat, with the user's uploads linked in under uploads/.
  * web_search, fetch_urls, pip_install, github_read, github_pull_request:
    the only ways anything leaves the home. LibreChat asks the user to
    approve each call first (toolApproval in librechat.yaml), showing
    exactly what will be sent: the search words, the addresses, the package
    names, the repo paths, the whole change. The fetcher (namespace sandbox)
    does the web ones and can only reach the public internet; the github
    sidecar (github_server.py) does the GitHub ones, for the homelab repo
    only. What comes back is saved into the chat's folder. In chats that
    hold the user's files these are refused outright.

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
GITHUB_URL = os.environ.get("SANDBOX_GITHUB_URL", "").rstrip("/")
GITHUB_REPO = os.environ.get("SANDBOX_GITHUB_REPO", "antodoms/homelab")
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
- run_code itself has no internet (use the tools below for that). Files stay between calls in the same chat. The user's attached files are in uploads/latest/ (just attached) and uploads/all/ (all of this chat); each run_code result lists them. They are read-only.
- Save results for the user in output/: pictures show in the chat, every file gets a download link. Put the links in your answer.
- Python 3 has numpy, pandas, scipy, matplotlib, pillow (with HEIC), opencv, scikit-image, openpyxl, xlsxwriter, python-docx, python-pptx, reportlab, pypdf, pdfplumber, qrcode, bs4, lxml. Shell has magick, ffmpeg, pdftotext, qpdf, exiftool, tesseract, pandoc, jq, sqlite3, zip. Fonts: DejaVu, Liberation, Noto, Noto Color Emoji.
- You do have internet access through tools: web_search, fetch_urls (saves pages/files into web/) and pip_install. Never tell the user you have no internet; call the tool. The user must approve each call, so ask for everything you need in one call, and never include personal details. They are not available in chats with the user's files.
- The homelab GitHub repo (%s): github_read gets files or the list of all files from main and saves them under repo/, so run_code can search them. github_pull_request proposes a change as a pull request: give the complete new content of every file you change (read it first). The user sees the whole change and approves it before it is sent; only the user can merge. Never put IP addresses, passwords or keys in the repo: it is public.""" % GITHUB_REPO + """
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
    {
        "name": "github_read",
        "description": (
            "Read the homelab GitHub repository (main branch): whole files, folder listings, or with tree=true the "
            "list of every file. Files are also saved under repo/ in this chat's folder for run_code. Only the "
            "paths are sent; the user approves them first. Not in chats with the user's files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "maxItems": 20,
                          "description": "Files or folders, e.g. [\"README.md\", \"addons/librechat/values.yaml\", \"docs\"]. \"\" is the top folder."},
                "tree": {"type": "boolean", "description": "Also list every file in the repo."},
            },
        },
    },
    {
        "name": "github_pull_request",
        "description": (
            "Propose a change to the homelab GitHub repository as a new pull request (a new branch off main). "
            "Give the COMPLETE new content of each changed or new file (read it with github_read first), and "
            "paths to delete. The user sees the whole change on a card and approves it first; they review and "
            "merge it on GitHub, you can't. Not for .github/ or secrets files. No IP addresses, passwords or keys: "
            "the repo is public. Not in chats with the user's files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short title, like a commit message."},
                "body": {"type": "string", "description": "What changes and why, for the reviewer."},
                "files": {
                    "type": "array", "maxItems": 30,
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "content": {"type": "string", "description": "The whole new file."},
                        },
                        "required": ["path", "content"],
                    },
                },
                "delete": {"type": "array", "items": {"type": "string"}, "description": "Paths to delete."},
            },
            "required": ["title", "body"],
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


def mongo_db():
    global _mongo
    if _mongo is None:
        from pymongo import MongoClient

        _mongo = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000, appname="sandbox")
    return _mongo.get_default_database()


def scan_dir(folder, stats):
    """[(path, mtime, name)] of LibreChat uploads (<file_id>__<name>) in folder."""
    found = []
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError:
        return found
    except OSError as e:
        stats["unreadable"] = stats.get("unreadable", 0) + 1
        W.log("can't read an uploads folder: %s" % type(e).__name__)
        return found
    for e in entries:
        try:
            if "__" not in e.name or not e.is_file(follow_symlinks=False):
                continue
            found.append((e.path, e.stat(follow_symlinks=False).st_mtime, e.name.split("__", 1)[1]))
        except OSError:
            stats["unreadable"] = stats.get("unreadable", 0) + 1
    return found


def user_dirs(user_id):
    # images/<user>/ and uploads/<user>/ as LibreChat mounts them (subPath),
    # and <user>/ in case the volume is mounted without one.
    return [os.path.join(FILES_DIR, sub, user_id) for sub in ("images", "uploads")] + [
        os.path.join(FILES_DIR, user_id)
    ]


def recent_uploads(user_id, stats):
    """The user's files uploaded in the last RECENT_UPLOAD_SECONDS, newest first."""
    now, found = time.time(), []
    for folder in user_dirs(user_id):
        found += [f for f in scan_dir(folder, stats) if now - f[1] < RECENT_UPLOAD_SECONDS]
    found.sort(key=lambda f: f[1], reverse=True)
    return found[:MAX_UPLOAD_LINKS]


def local_path(user_id, filepath, stats):
    """The file on the volume for a LibreChat filepath like /images/<user>/<name>."""
    parts = str(filepath or "").split("?", 1)[0].strip("/").split("/")
    if len(parts) != 3 or parts[0] not in ("images", "uploads") or parts[1] != user_id:
        stats["skipped"] = stats.get("skipped", 0) + 1
        return None
    name = parts[2]
    if name in ("", ".", "..") or "\x00" in name:
        stats["skipped"] = stats.get("skipped", 0) + 1
        return None
    for path in (os.path.join(FILES_DIR, parts[0], user_id, name), os.path.join(FILES_DIR, user_id, name)):
        try:
            st = os.stat(path, follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError:
            stats["unreadable"] = stats.get("unreadable", 0) + 1
            return None
        if not os.path.isfile(path) or os.path.islink(path):
            continue
        return path, st.st_mtime
    stats["missing"] = stats.get("missing", 0) + 1
    return None


def chat_files(user_id, conv_id, stats):
    """The files this chat carries, from LibreChat's database, newest first.

    Uploads are tied to a chat through its messages (and the conversation's
    file list), not through the file record itself.
    """
    from bson import ObjectId

    db = mongo_db()
    ids = []
    chat = {"conversationId": conv_id, "user": user_id}
    for m in db["messages"].find(chat, {"files.file_id": 1}).limit(2000):
        for f in m.get("files") or []:
            if isinstance(f, dict) and isinstance(f.get("file_id"), str):
                ids.append(f["file_id"])
    conv = db["conversations"].find_one(chat, {"files": 1}) or {}
    ids += [f for f in conv.get("files") or [] if isinstance(f, str)]
    ids = list(dict.fromkeys(ids))
    stats["ids"] = len(ids)
    if not ids:
        return []
    owner = ObjectId(user_id) if ObjectId.is_valid(user_id) else user_id
    found = []
    for rec in db["files"].find({"file_id": {"$in": ids[:1000]}, "user": owner},
                                {"filepath": 1, "filename": 1, "source": 1}):
        stats["records"] = stats.get("records", 0) + 1
        if rec.get("source", "local") != "local":
            stats["skipped"] = stats.get("skipped", 0) + 1
            continue
        hit = local_path(user_id, rec.get("filepath"), stats)
        if not hit:
            continue
        path, mtime = hit
        # The original name, with the stored extension (images become PNG).
        base = os.path.splitext(os.path.basename(str(rec.get("filename") or "")))[0] or "file"
        found.append((path, mtime, base + os.path.splitext(path)[1]))
    found.sort(key=lambda f: f[1], reverse=True)
    return found[:MAX_UPLOAD_LINKS]


def find_uploads(ctx):
    """(files, private, why): the chat's files and whether it counts as private.

    Fails closed: if the database can't be asked, the chat is private.
    Logs counts only, never names or ids.
    """
    user, conv, key = ctx["user"], ctx["conv"], ctx["key"]
    stats = {}
    files, why, private = [], "", key in PRIVATE_KEYS
    if conv:
        try:
            files = chat_files(user, conv, stats)
            why = "chat has files" if files or stats.get("ids") else ""
        except Exception as e:  # noqa: BLE001 - can't tell, so private
            stats["db_error"] = type(e).__name__
            why = "database check failed"
            private = True
    if not files:
        # A brand-new chat may not be saved yet: use what was just uploaded.
        files = recent_uploads(user, stats)
        if files:
            why = why or "recent upload"
    if files or why:
        private = True
    if private:
        PRIVATE_KEYS.add(key)
    W.log("uploads: chat_id=%s private=%s (%s) found=%d %s" % (
        "yes" if conv else "no", private, why or ("earlier" if private else "no files"), len(files),
        " ".join("%s=%s" % kv for kv in sorted(stats.items()))))
    return files, private


def is_private(ctx):
    return find_uploads(ctx)[1]


# --- uploads ------------------------------------------------------------------


def link_uploads(ws, files):
    """uploads/latest (the newest batch) and uploads/all, as read-only links."""
    top = os.path.join(ws, "uploads")
    shutil.rmtree(top, ignore_errors=True)
    if not files:
        return []
    batch = files[:1]
    for f in files[1:]:
        if batch[-1][1] - f[1] > BATCH_GAP:
            break
        batch.append(f)
    names = {}
    for sub, items in (("latest", list(reversed(batch))), ("all", files)):
        d = os.path.join(top, sub)
        os.makedirs(d)
        used = set()
        for path, _, name in items:
            name = re.sub(r"[/\x00]", "_", name).lstrip(".") or "file"
            base, ext = os.path.splitext(name)
            n, final = 2, name
            while final in used:
                final = "%s_%d%s" % (base, n, ext)
                n += 1
            used.add(final)
            os.symlink(path, os.path.join(d, final))
            names.setdefault(sub, []).append(final)
    return names.get("latest", [])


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


def fetcher(path, body, timeout=330, base=None):
    base = FETCHER_URL if base is None else base
    if not base:
        raise ToolError("Internet access isn't set up.")
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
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
    if is_private(ctx):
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
    files, private = find_uploads(ctx)
    # Chats without the user's files don't get them: those chats may use
    # the (approved) web tools.
    latest = link_uploads(ws, files if private else [])
    if latest:
        head.append("uploads/latest/ (%d): %s" % (len(latest), ", ".join(latest)))
        if len(files) > len(latest):
            head.append("uploads/all/ has all %d files of this chat." % len(files))
    elif re.search(r"uploads", code):
        # Fail fast: a small model otherwise keeps searching other folders.
        there = W.files_listing(ws)
        raise ToolError(
            "Not run: no files from the user are attached to this chat, so uploads/ is empty. "
            "Don't look for them elsewhere. Tell the user you can't see the files and ask them to "
            "attach them again in this message box." + ("\nFolder: " + "; ".join(there) if there else "\nFolder is empty.")
        )
    else:
        head.append("uploads/: none (no files attached in this chat).")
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


def github(path, body):
    if not GITHUB_URL:
        raise ToolError("GitHub access isn't set up.")
    return fetcher(path, body, timeout=120, base=GITHUB_URL)


MAX_REPO_TEXT = 6000


def tool_github_read(ctx, args):
    refuse_if_private(ctx)
    paths = args.get("paths") or []
    if isinstance(paths, str):
        paths = [paths]
    tree = bool(args.get("tree"))
    if not paths and not tree:
        paths = [""]
    r = github("/read", {"paths": paths, "tree": tree})
    ws, _ = WS.open(ctx["key"])
    repo = os.path.realpath(os.path.join(ws, "repo"))
    os.makedirs(repo, exist_ok=True)
    lines, texts = [], []
    if "tree" in r:
        with open(os.path.join(repo, "FILES.txt"), "w") as fh:
            fh.write("\n".join(r["tree"]) + "\n")
        lines.append("%d paths in the repo%s, saved as repo/FILES.txt. Top folders: %s" % (
            len(r["tree"]), " (list cut short by GitHub)" if r.get("truncated") else "",
            ", ".join(p for p in r["tree"] if p.endswith("/") and p.count("/") == 1)))
    for f in r.get("files", []):
        if "error" in f:
            lines.append("%s: %s" % (f["path"], f["error"]))
        elif "listing" in f:
            lines.append("%s holds: %s" % (f["path"], ", ".join(f["listing"])))
        else:
            dest = os.path.realpath(os.path.join(repo, f["path"]))
            if dest.startswith(repo + os.sep):
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "w") as fh:
                    fh.write(f["text"])
            lines.append("%s (%s) saved as repo/%s" % (f["path"], W.human(f["size"]), f["path"]))
            texts.append(f)
    if texts:
        each = max(800, MAX_REPO_TEXT // len(texts))
        for f in texts:
            t = f["text"]
            cut = " [cut: read the rest from repo/%s with run_code]" % f["path"] if len(t) > each else ""
            lines.append("=== %s\n%s%s" % (f["path"], t[:each], cut))
    return [{"type": "text", "text": "\n".join(lines) or "Nothing found."}], False


def tool_github_pull_request(ctx, args):
    refuse_if_private(ctx)
    body = {k: args.get(k) for k in ("title", "body", "files", "delete") if args.get(k) is not None}
    r = github("/pr", body)
    text = ("Opened pull request #%d: %s (branch %s, %d file(s)). Give the user this link; they review and "
            "merge it on GitHub." % (r["number"], r["url"], r["branch"], r["changes"]))
    return [{"type": "text", "text": text}], False


HANDLERS = {
    "github_read": tool_github_read,
    "github_pull_request": tool_github_pull_request,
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
    W.log("sandbox MCP on 127.0.0.1:8000, downloads on :8001, fetcher=%s search=%s github=%s" % (bool(FETCHER_URL), bool(SEARXNG_URL), bool(GITHUB_URL)))
    Server(("127.0.0.1", int(os.environ.get("SANDBOX_PORT", "8000"))), MCPHandler).serve_forever()


if __name__ == "__main__":
    main()
