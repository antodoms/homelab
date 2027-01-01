"""Fetcher: the only part of the chat sandbox that reaches the internet.
Namespace `sandbox`, addons/sandbox; docs/sandbox.md.

It runs no model-written code. It does three fixed things, each asked for
by a tool call the user approved in the chat (LibreChat toolApproval):
  POST /fetch {"urls": [...]}         GET each address, return the bytes
  POST /pip   {"packages": [...]}     download wheels from PyPI
  GET  /healthz
It has no LibreChat volume, no secrets and no service account token, and
its init container blocks the home network, the cluster and every other
private range with iptables (except the cluster DNS server), so even an
approved address can only be on the public internet.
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin, urlparse

import requests

PORT = int(os.environ.get("SANDBOX_PORT", "8080"))
WORK_DIR = os.environ.get("SANDBOX_WORK_DIR", "/work")
MAX_URLS = 10
MAX_BYTES_EACH = 20 * 1024 * 1024
MAX_BYTES_TOTAL = 50 * 1024 * 1024
MAX_WHEEL_BYTES = 300 * 1024 * 1024
MAX_REDIRECTS = 5
UA = "Mozilla/5.0 (compatible; homelab-sandbox/0.1)"
# A package name with an optional version, nothing else: no URLs, paths or
# pip options can get through.
PACKAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}(\[[A-Za-z0-9,._-]+\])?((==|>=|<=|~=|!=|<|>)[A-Za-z0-9.*+!-]{1,40})?$")
JOB = threading.Semaphore(2)


def log(msg):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), msg, flush=True)


def same_site(a, b):
    """Redirects are followed only within the approved site (www. ignored)."""
    ha, hb = (urlparse(a).hostname or "").lower(), (urlparse(b).hostname or "").lower()
    strip = lambda h: h[4:] if h.startswith("www.") else h  # noqa: E731
    return strip(ha) == strip(hb)


def fetch_one(session, url, budget):
    result = {"url": url}
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        if urlparse(current).scheme not in ("http", "https"):
            result["error"] = "only http and https addresses"
            return result, 0
        r = session.get(current, allow_redirects=False, stream=True, timeout=(10, 30))
        if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
            nxt = urljoin(current, r.headers.get("location", ""))
            r.close()
            if not same_site(url, nxt):
                result["error"] = "redirects to another site, not approved: %s" % nxt
                result["redirect"] = nxt
                return result, 0
            current = nxt
            continue
        limit = min(MAX_BYTES_EACH, budget)
        data = b""
        for chunk in r.iter_content(65536):
            data += chunk
            if len(data) > limit:
                r.close()
                result["error"] = "larger than %d MB, stopped" % (limit // 2**20)
                return result, 0
        result.update(
            {
                "status": r.status_code,
                "final_url": current,
                "content_type": r.headers.get("content-type", ""),
                "b64": base64.b64encode(data).decode(),
                "size": len(data),
            }
        )
        return result, len(data)
    result["error"] = "too many redirects"
    return result, 0


def do_fetch(body):
    urls = body.get("urls") or []
    if not isinstance(urls, list) or not urls or len(urls) > MAX_URLS:
        return 400, {"error": "give 1-%d addresses" % MAX_URLS}
    session = requests.Session()
    session.headers["User-Agent"] = UA
    session.trust_env = False
    out, budget = [], MAX_BYTES_TOTAL
    for url in urls:
        try:
            res, used = fetch_one(session, str(url), budget)
        except requests.RequestException as e:
            res, used = {"url": url, "error": e.__class__.__name__ + ": " + str(e)[:200]}, 0
        budget -= used
        out.append(res)
        log("fetch %s -> %s" % (urlparse(str(url)).hostname, res.get("status") or str(res.get("error", ""))[:60]))
    return 200, {"results": out}


def do_pip(body):
    pkgs = body.get("packages") or []
    if not isinstance(pkgs, list) or not pkgs or len(pkgs) > 20 or not all(isinstance(p, str) and PACKAGE.match(p) for p in pkgs):
        return 400, {"error": "give 1-20 package names, optionally with a version (e.g. qrcode==8.3.1)"}
    dest = tempfile.mkdtemp(dir=WORK_DIR)
    try:
        # Wheels only: nothing from the package runs here (no setup.py).
        cmd = [sys.executable, "-m", "pip", "download", "--no-cache-dir", "--only-binary=:all:",
               "--index-url", "https://pypi.org/simple", "--dest", dest] + pkgs
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=300,
                           env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": dest, "PIP_DISABLE_PIP_VERSION_CHECK": "1"})
        wheels, total = [], 0
        for f in sorted(os.listdir(dest)):
            size = os.path.getsize(os.path.join(dest, f))
            total += size
            if total > MAX_WHEEL_BYTES:
                return 200, {"exit_code": 1, "output": "Downloads exceed %d MB, stopped." % (MAX_WHEEL_BYTES // 2**20), "wheels": []}
            with open(os.path.join(dest, f), "rb") as fh:
                wheels.append({"name": f, "b64": base64.b64encode(fh.read()).decode()})
        log("pip download %s -> rc=%d, %d wheels" % (" ".join(pkgs), p.returncode, len(wheels)))
        return 200, {"exit_code": p.returncode, "output": (p.stdout + p.stderr)[-3000:], "wheels": wheels}
    finally:
        shutil.rmtree(dest, ignore_errors=True)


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
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        routes = {"/fetch": do_fetch, "/pip": do_pip}
        if self.path not in routes:
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 100_000:
            return self._send(400, {"error": "bad length"})
        if not JOB.acquire(timeout=60):
            return self._send(503, {"error": "busy"})
        try:
            status, result = routes[self.path](json.loads(self.rfile.read(length)))
        except ValueError as e:
            status, result = 400, {"error": str(e)}
        finally:
            JOB.release()
        self._send(status, result)


class Server(ThreadingHTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    os.makedirs(WORK_DIR, exist_ok=True)
    log("fetcher listening on :%d" % PORT)
    Server(("0.0.0.0", PORT), Handler).serve_forever()
