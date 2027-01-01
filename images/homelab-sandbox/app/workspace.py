"""Workspaces and sandboxed runs, shared by the private and online sandboxes.

A workspace is a folder kept for one chat (user + conversation), so files
made in one step are there for the next. It is deleted after a day without
use, and whenever the pod restarts (it lives on a memory-backed emptyDir).
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PYTHON = sys.executable

WALL_SECONDS = int(os.environ.get("SANDBOX_WALL_SECONDS", "150"))
IDLE_SECONDS = int(os.environ.get("SANDBOX_IDLE_HOURS", "24")) * 3600
MAX_OUTPUT_CHARS = 3000
KEY = re.compile(r"^[0-9a-f]{32}$")

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def log(msg):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), msg, flush=True)


def workspace_key(user_id, conversation_id):
    """Opaque folder name for one chat (no ids in paths or logs)."""
    raw = "%s/%s" % (user_id or "-", conversation_id or "-")
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


class Workspaces:
    def __init__(self, root):
        self.root = os.path.join(root, "ws")
        os.makedirs(self.root, exist_ok=True)
        # Leftovers from before a restart.
        for entry in os.listdir(self.root):
            shutil.rmtree(os.path.join(self.root, entry), ignore_errors=True)
        self.lock = threading.Lock()
        threading.Thread(target=self._cleanup_loop, daemon=True).start()

    def path(self, key):
        if not KEY.match(key):
            raise ValueError("bad workspace key")
        return os.path.join(self.root, key)

    def open(self, key):
        ws = self.path(key)
        new = not os.path.isdir(ws)
        for sub in ("output", ".home", ".tmp"):
            os.makedirs(os.path.join(ws, sub), exist_ok=True)
        os.utime(ws)
        return ws, new

    def _cleanup_loop(self):
        while True:
            time.sleep(600)
            now = time.time()
            for entry in os.listdir(self.root):
                p = os.path.join(self.root, entry)
                try:
                    if now - os.stat(p).st_mtime > IDLE_SECONDS:
                        shutil.rmtree(p, ignore_errors=True)
                        log("workspace removed after %d h idle" % (IDLE_SECONDS // 3600))
                except FileNotFoundError:
                    pass


def snapshot(folder):
    """{relative path: (mtime, size)} of the files under folder."""
    out = {}
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            p = os.path.join(root, f)
            try:
                st = os.lstat(p)
            except FileNotFoundError:
                continue
            if os.path.islink(p):
                continue
            out[os.path.relpath(p, folder)] = (st.st_mtime_ns, st.st_size)
    return out


def cut(text, limit=MAX_OUTPUT_CHARS):
    if len(text) <= limit:
        return text
    # Keep the start and the end: errors are usually at the end.
    head = limit // 3
    return text[:head] + "\n... (%d characters cut) ...\n" % (len(text) - limit) + text[-(limit - head):]


def tidy(text, ws):
    """Shorter tracebacks for a small model: no sandbox frames, short paths."""
    text = text.replace(ws.rstrip("/") + "/", "")
    out, skipping = [], False
    for line in text.splitlines():
        if line.startswith('  File "'):
            skipping = "sandbox_boot.py" in line or "<frozen runpy>" in line
            if skipping:
                continue
        elif skipping and line.startswith("    "):
            continue
        else:
            skipping = False
        out.append(line)
    return "\n".join(out).replace(".run.py", "your script").replace(".run.sh", "your script")


def run(ws, language, code, mode, extra_env=None):
    """Runs code in the workspace. Returns (exit_code, timed_out, output, changed_output_files)."""
    if language not in ("python", "bash"):
        raise ValueError("language must be python or bash")
    name = ".run.py" if language == "python" else ".run.sh"
    script = os.path.join(ws, name)
    with open(script, "w") as fh:
        fh.write(code)
    outdir = os.path.join(ws, "output")
    before = snapshot(outdir)
    home = os.path.join(ws, ".home")
    env = {
        "PATH": os.path.join(home, ".local", "bin") + ":/usr/local/bin:/usr/bin:/bin",
        "HOME": home,
        "PYTHONUSERBASE": os.path.join(home, ".local"),
        "XDG_CACHE_HOME": os.path.join(home, ".cache"),
        "MPLCONFIGDIR": os.path.join(home, ".cache", "matplotlib"),
        "MPLBACKEND": "Agg",
        "TMPDIR": os.path.join(ws, ".tmp"),
        "LANG": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "OMP_NUM_THREADS": "2",
        "OPENBLAS_NUM_THREADS": "2",
        "MKL_NUM_THREADS": "2",
        "MALLOC_ARENA_MAX": "2",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "SANDBOX_MEMORY_MB": os.environ.get("SANDBOX_MEMORY_MB", "2048"),
        "SANDBOX_CPU_SECONDS": os.environ.get("SANDBOX_CPU_SECONDS", "120"),
    }
    env.update(extra_env or {})
    proc = subprocess.Popen(
        [PYTHON, "-I", os.path.join(HERE, "sandbox_boot.py"), mode, language, script],
        cwd=ws,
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
    # Nothing the run started may outlive it.
    try:
        os.killpg(proc.pid, 9)
    except ProcessLookupError:
        pass
    try:
        os.unlink(script)
    except FileNotFoundError:
        pass
    after = snapshot(outdir)
    changed = sorted(p for p, v in after.items() if before.get(p) != v)
    return proc.returncode, timed_out, cut(tidy(out.decode("utf-8", "replace"), ws)), changed


def files_listing(ws, limit=25):
    """Short listing for the model: uploads as counts, other files by name."""
    lines = []
    up = os.path.join(ws, "uploads")
    for sub in ("latest", "all"):
        d = os.path.join(up, sub)
        if os.path.isdir(d):
            lines.append("uploads/%s/: %d files" % (sub, len(os.listdir(d))))
    for root, dirs, files in os.walk(ws, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and os.path.join(root, d) != up)
        rel = os.path.relpath(root, ws)
        for f in sorted(files):
            if f.startswith("."):
                continue
            p = os.path.join(root, f)
            try:
                size = os.stat(p).st_size
            except OSError:
                continue
            lines.append("%s (%s)" % (os.path.normpath(os.path.join(rel, f)), human(size)))
            if len(lines) >= limit:
                lines.append("...")
                return lines
    return lines


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%d %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0
