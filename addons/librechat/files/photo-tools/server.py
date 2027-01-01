"""photo-tools: a small MCP server that gives the homelab chat's model real
tools for photos: a ready-made collage and a sandbox that runs Python.

It runs as a sidecar next to LibreChat, listens on 127.0.0.1 only (so only
LibreChat, in the same pod, can call it), and reads the photos LibreChat
saved on its uploads volume (mounted read-only). Standard library only;
Pillow is used inside the sandbox.

Every job (collage or script) runs in a fresh folder in a child process
started through sandbox_boot.py, which sets memory/CPU limits and a seccomp
filter with no network before any job code runs. The folder is deleted
afterwards. Docs: docs/librechat.md ("Photo tools").

MCP transport: Streamable HTTP, answering each POST with plain JSON (no SSE
stream), which the spec allows.
"""

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGES_DIR = os.environ.get("PHOTO_TOOLS_IMAGES_DIR", "/photos")
WORK_DIR = os.environ.get("PHOTO_TOOLS_WORK_DIR", "/work")
LISTEN = os.environ.get("PHOTO_TOOLS_LISTEN", "127.0.0.1")
PORT = int(os.environ.get("PHOTO_TOOLS_PORT", "8000"))
WALL_SECONDS = int(os.environ.get("SANDBOX_WALL_SECONDS", "90"))
PYTHON = sys.executable

PHOTO_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic")
OUT_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")
USER_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# Photos uploaded within this many seconds of each other count as one batch.
BATCH_GAP = 10 * 60
MAX_PHOTOS = 20
LIST_LIMIT = 30
MAX_OUTPUTS = 4
MAX_TEXT = 4000

PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]

INSTRUCTIONS = (
    "These tools work on the photos the user uploaded to this chat. You can "
    "make real images: never tell the user to use Canva or another app. For a "
    "collage call make_collage (leave photos empty to use the latest upload). "
    "For anything else (resize, crop, rotate, add text, combine, convert) "
    "write Python with Pillow and call run_python. The finished picture is "
    "shown to the user automatically; you only see a short note about it."
)

TOOLS = [
    {
        "name": "list_photos",
        "description": (
            "List the photos the user uploaded recently, newest first, as numbers "
            "#1, #2, ... (#1 = newest). Use the numbers in make_collage or run_python."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "make_collage",
        "description": (
            "Make a photo collage from the user's uploaded photos and show it to them. "
            "With no photos given it uses the latest batch of uploaded photos, in upload "
            "order. Good for a phone status or story."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "photos": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1},
                    "description": "Optional photo numbers from list_photos, in the order to place them. Empty = latest upload.",
                },
                "layout": {
                    "type": "string",
                    "enum": ["mosaic", "grid", "hero"],
                    "description": "mosaic: rows that keep each photo's shape (default). grid: equal tiles. hero: first photo big on top.",
                },
                "canvas": {
                    "type": "string",
                    "enum": ["story", "portrait", "square", "landscape"],
                    "description": "story = 1080x1920 phone status (default), portrait = 1080x1350, square = 1080x1080, landscape = 1920x1080.",
                },
                "caption": {"type": "string", "description": "Optional short text, e.g. 'Happy 5th anniversary'."},
                "caption_position": {"type": "string", "enum": ["bottom", "top"]},
                "background": {"type": "string", "description": "Colour name or #hex for the gaps and caption band. Default white."},
                "gap": {"type": "integer", "minimum": 0, "maximum": 80, "description": "Space between photos in pixels. Default 12."},
                "corner_radius": {"type": "integer", "minimum": 0, "maximum": 120, "description": "Rounded photo corners in pixels. Default 0."},
            },
        },
    },
    {
        "name": "run_python",
        "description": (
            "Run a Python 3 script in a locked sandbox (no internet, about 1 GB memory, "
            "60 s). Only the standard library and Pillow (PIL) are available. The chosen "
            "photos are in the working folder as photo_01.png, photo_02.png, ... Save "
            "pictures to the folder output/ (PNG or JPEG); up to 4 are shown to the user. "
            "print() output is returned to you."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "The Python script."},
                "photos": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1},
                    "description": "Optional photo numbers from list_photos. Empty = latest upload.",
                },
            },
            "required": ["code"],
        },
    },
]

# One job at a time: bounds memory, and the GPU serves one chat at a time anyway.
JOB_LOCK = threading.Semaphore(1)


class ToolError(Exception):
    pass


def log(msg):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), msg, flush=True)


# --- photos ----------------------------------------------------------------


def user_photos(user_id):
    """The user's uploaded photos, newest first: [(path, mtime, name)]."""
    if not user_id or not USER_ID.match(user_id):
        raise ToolError("No user id from the chat; the photo tools can't find your photos.")
    folder = os.path.join(IMAGES_DIR, user_id)
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError:
        return []
    photos = []
    for e in entries:
        # LibreChat saves chat photos as <file_id>__<original name>.<ext>;
        # anything else (such as the avatar) is skipped.
        if "__" not in e.name or not e.name.lower().endswith(PHOTO_EXT):
            continue
        if not e.is_file(follow_symlinks=False):
            continue
        name = e.name.split("__", 1)[1]
        photos.append((e.path, e.stat(follow_symlinks=False).st_mtime, name))
    photos.sort(key=lambda p: p[1], reverse=True)
    return photos


def latest_batch(photos):
    if not photos:
        return []
    batch = [photos[0]]
    for p in photos[1:]:
        if batch[-1][1] - p[1] > BATCH_GAP or len(batch) >= MAX_PHOTOS:
            break
        batch.append(p)
    return list(reversed(batch))  # upload order


def pick(user_id, numbers):
    photos = user_photos(user_id)[:LIST_LIMIT]
    if not photos:
        raise ToolError("No uploaded photos found. Ask the user to attach the photos to the chat first.")
    if not numbers:
        return latest_batch(photos)
    chosen = []
    for n in numbers[:MAX_PHOTOS]:
        if not isinstance(n, int) or n < 1 or n > len(photos):
            raise ToolError("Photo #%s doesn't exist; call list_photos (there are %d)." % (n, len(photos)))
        chosen.append(photos[n - 1])
    return chosen


# --- sandbox ---------------------------------------------------------------


def run_sandboxed(workdir, script, args):
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": workdir,
        "TMPDIR": os.path.join(workdir, "tmp"),
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "SANDBOX_MEMORY_MB": os.environ.get("SANDBOX_MEMORY_MB", "1200"),
        "SANDBOX_CPU_SECONDS": os.environ.get("SANDBOX_CPU_SECONDS", "60"),
    }
    os.makedirs(env["TMPDIR"], exist_ok=True)
    proc = subprocess.Popen(
        [PYTHON, "-I", os.path.join(HERE, "sandbox_boot.py"), script] + args,
        cwd=workdir,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        close_fds=True,
    )
    try:
        out, _ = proc.communicate(timeout=WALL_SECONDS)
        timed_out = False
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, 9)
        out, _ = proc.communicate()
        timed_out = True
    # Nothing the job started may outlive it.
    try:
        os.killpg(proc.pid, 9)
    except ProcessLookupError:
        pass
    text = out.decode("utf-8", "replace")
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + "\n... (output cut)"
    return proc.returncode, timed_out, text


def job_dir():
    return tempfile.mkdtemp(prefix="job-", dir=WORK_DIR)


def copy_photos(chosen, workdir):
    paths = []
    for i, (src, _, _) in enumerate(chosen, 1):
        ext = os.path.splitext(src)[1].lower()
        dst = os.path.join(workdir, "photo_%02d%s" % (i, ext))
        shutil.copyfile(src, dst)
        paths.append(dst)
    return paths


def image_content(path):
    with open(path, "rb") as fh:
        data = fh.read()
    ext = os.path.splitext(path)[1].lower()
    mime = {".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}.get(ext, "image/jpeg")
    return {"type": "image", "data": base64.b64encode(data).decode(), "mimeType": mime}, len(data)


MAX_IMAGE_BYTES = 8 * 1024 * 1024


def collect_outputs(workdir):
    outdir = os.path.join(workdir, "output")
    if not os.path.isdir(outdir):
        return [], []
    found = []
    for root, _, files in os.walk(outdir, followlinks=False):
        for f in sorted(files):
            p = os.path.join(root, f)
            if f.lower().endswith(OUT_EXT) and not os.path.islink(p):
                found.append(p)
    images, notes = [], []
    for p in found[:MAX_OUTPUTS]:
        size = os.path.getsize(p)
        if size > MAX_IMAGE_BYTES:
            notes.append("%s skipped: %d MB is too big to show (max 8 MB); save a smaller JPEG." % (os.path.basename(p), size // 2**20))
            continue
        content, _ = image_content(p)
        images.append(content)
        notes.append("%s shown to the user (%d KB)." % (os.path.relpath(p, workdir), size // 1024))
    if len(found) > MAX_OUTPUTS:
        notes.append("%d more pictures not shown (max %d)." % (len(found) - MAX_OUTPUTS, MAX_OUTPUTS))
    return images, notes


# --- tools -----------------------------------------------------------------


def fmt_age(mtime):
    age = int(time.time() - mtime)
    if age < 90:
        return "just now"
    if age < 5400:
        return "%d min ago" % (age // 60)
    if age < 48 * 3600:
        return "%d h ago" % (age // 3600)
    return "%d days ago" % (age // 86400)


def tool_list_photos(user_id, _args):
    photos = user_photos(user_id)[:LIST_LIMIT]
    if not photos:
        return [{"type": "text", "text": "No uploaded photos found."}], False
    batch = {p[0] for p in latest_batch(photos)}
    lines = []
    for i, (path, mtime, name) in enumerate(photos, 1):
        mark = "  (latest upload)" if path in batch else ""
        lines.append("#%d %s, uploaded %s%s" % (i, name, fmt_age(mtime), mark))
    return [{"type": "text", "text": "\n".join(lines)}], False


def tool_make_collage(user_id, args):
    chosen = pick(user_id, args.get("photos") or [])
    workdir = job_dir()
    try:
        paths = copy_photos(chosen, workdir)
        os.makedirs(os.path.join(workdir, "output"))
        job = {
            "photos": [os.path.basename(p) for p in paths],
            "output": "output/collage.jpg",
            "layout": args.get("layout") or "mosaic",
            "canvas": args.get("canvas") or "story",
            "caption": str(args.get("caption") or "")[:120],
            "caption_position": args.get("caption_position") or "bottom",
            "background": str(args.get("background") or "white")[:40],
            "gap": args.get("gap", 12),
            "corner_radius": args.get("corner_radius", 0),
        }
        with open(os.path.join(workdir, "job.json"), "w") as fh:
            json.dump(job, fh)
        code, timed_out, text = run_sandboxed(workdir, os.path.join(HERE, "collage.py"), ["job.json"])
        images, _ = collect_outputs(workdir)
        if timed_out or code != 0 or not images:
            log("collage failed: rc=%s timeout=%s %s" % (code, timed_out, text[-500:]))
            raise ToolError("The collage failed: %s" % (text.strip()[-600:] or "no output"))
        note = "Collage made from %d photos (%s) and shown to the user: %s." % (
            len(chosen), ", ".join(n for _, _, n in chosen), text.strip())
        return images + [{"type": "text", "text": note}], False
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def tool_run_python(user_id, args):
    code_text = args.get("code")
    if not isinstance(code_text, str) or not code_text.strip():
        raise ToolError("No code given.")
    if len(code_text) > 100_000:
        raise ToolError("The script is too long (max 100 KB).")
    try:
        chosen = pick(user_id, args.get("photos") or [])
    except ToolError:
        chosen = []  # a script may not need photos
    workdir = job_dir()
    try:
        copy_photos(chosen, workdir)
        os.makedirs(os.path.join(workdir, "output"))
        script = os.path.join(workdir, "main.py")
        with open(script, "w") as fh:
            fh.write(code_text)
        rc, timed_out, text = run_sandboxed(workdir, script, [])
        images, notes = collect_outputs(workdir)
        status = "timed out after %d s" % WALL_SECONDS if timed_out else "exit code %s" % rc
        summary = ["Script finished: %s." % status]
        if chosen:
            summary.append("Photos given: " + ", ".join("photo_%02d = %s" % (i, n) for i, (_, _, n) in enumerate(chosen, 1)))
        summary += notes
        if not images:
            summary.append("No pictures in output/.")
        summary.append("Output:\n" + (text or "(none)"))
        return images + [{"type": "text", "text": "\n".join(summary)}], bool(timed_out or rc != 0)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


HANDLERS = {
    "list_photos": tool_list_photos,
    "make_collage": tool_make_collage,
    "run_python": tool_run_python,
}


def call_tool(user_id, params):
    name = params.get("name")
    args = params.get("arguments") or {}
    handler = HANDLERS.get(name)
    if not handler:
        return {"content": [{"type": "text", "text": "Unknown tool %s" % name}], "isError": True}
    if not JOB_LOCK.acquire(timeout=WALL_SECONDS):
        return {"content": [{"type": "text", "text": "Busy with another job; try again."}], "isError": True}
    start = time.time()
    try:
        content, is_error = handler(user_id, args)
    except ToolError as e:
        content, is_error = [{"type": "text", "text": str(e)}], True
    except Exception as e:  # noqa: BLE001 - report, don't crash the server
        log("tool %s crashed: %r" % (name, e))
        content, is_error = [{"type": "text", "text": "Tool error: %s" % e}], True
    finally:
        JOB_LOCK.release()
    log("tool %s done in %.1fs error=%s" % (name, time.time() - start, is_error))
    return {"content": content, "isError": is_error}


# --- MCP over HTTP ---------------------------------------------------------


def handle_rpc(msg, user_id):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    method = msg.get("method")
    if "id" not in msg:
        return None  # notification
    rid = msg["id"]
    params = msg.get("params") or {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[1]
        result = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "photo-tools", "version": "0.1.0"},
            "instructions": INSTRUCTIONS,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        result = call_tool(user_id, params)
    else:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Method not found: %s" % method}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "photo-tools"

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
        if data:
            self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, {"ok": True})
        # No server-to-client stream.
        self._send(405, headers={"Allow": "POST"})

    def do_DELETE(self):
        self._send(200)

    def do_POST(self):
        if self.path.split("?")[0] != "/mcp":
            return self._send(404)
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1_000_000:
            return self._send(413 if length else 400)
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            return self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
        user_id = (self.headers.get("X-User-Id") or "").strip()
        headers = {}
        batch = body if isinstance(body, list) else [body]
        if any(isinstance(m, dict) and m.get("method") == "initialize" for m in batch):
            headers["Mcp-Session-Id"] = uuid.uuid4().hex
        replies = [r for r in (handle_rpc(m, user_id) for m in batch) if r is not None]
        if not replies:
            return self._send(202, headers=headers)
        self._send(200, replies if isinstance(body, list) else replies[0], headers)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # A client that hangs up early is not worth a traceback.
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def main():
    os.makedirs(WORK_DIR, exist_ok=True)
    # Leftovers from a crash.
    for entry in os.listdir(WORK_DIR):
        shutil.rmtree(os.path.join(WORK_DIR, entry), ignore_errors=True)
    server = Server((LISTEN, PORT), Handler)
    log("photo-tools listening on %s:%d, photos in %s" % (LISTEN, PORT, IMAGES_DIR))
    server.serve_forever()


if __name__ == "__main__":
    main()
