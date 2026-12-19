#!/usr/bin/env python3
"""tekto IDE: your project in the browser, with tekto running next to it.

  tekto --ide [--port 8765] [--no-open]

A local web page with a file tree, an editor (Monaco), search, git diffs, terminals (tekto itself and a shell)
and a settings page for tekto: session defaults, the model server, checks, hooks, MCP servers, instructions and
memory. The server binds to 127.0.0.1 only and needs a secret token that is new every start.

Python standard library only. On the first start it downloads the editor and terminal (Monaco and xterm.js,
about 15 MB, checked against npm's sha512) into ~/.local/share/tekto/ide/; after that it works offline.
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import http.cookies
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import termios
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import tekto as T

STATIC = T.HOME_DIR / "ide"
VENDOR = T.DATA / "ide" / "vendor"
PROFILE = T.CONF / "ide.json"
CONFIG_ENV = T.HOME_DIR / "config.env"
PACKAGES = [   # (npm package, version, [(path in the tarball, path under VENDOR)])
    ("monaco-editor", "0.52.2", [("package/min/vs/", "monaco/vs/")]),
    ("@xterm/xterm", "6.0.0", [("package/lib/xterm.js", "xterm/xterm.js"), ("package/css/xterm.css", "xterm/xterm.css")]),
    ("@xterm/addon-fit", "0.11.0", [("package/lib/addon-fit.js", "xterm/addon-fit.js")]),
]
DEFAULT_PROFILE = {"mode": "ask", "plan": False, "effort": "high", "web": "ask", "memory": True, "check": True,
                   "hooks": True, "mcp": True, "showBrowser": False, "continue": True}
CONFIG_KEYS = {   # config.env keys the settings page edits, with the values they may take
    "PORT": r"\d{2,5}", "HOST": r"[\w.:-]+", "CTX": r"\d{3,7}", "BACKEND": r"auto|strata|llamacpp",
    "EFFORT": r"off|low|high|xhigh", "STRATA_BUILD": r"[\w.-]+", "STRATA_KV": r"[\w.-]+", "STRATA_SOURCE": r"[\w.-]+",
    "VISION": r"[01]", "THREADS": r"\d{1,3}",
}
SCROLLBACK = 512 << 10        # bytes of terminal output kept for a reloaded page
MAX_FILE = 5 << 20            # the editor opens files up to this size


# ════════════════════════════════════════════════════════════════════════ the editor and terminal (vendored)
def ensure_vendor():
    marker = VENDOR / "versions.json"
    want = {name: ver for name, ver, _ in PACKAGES}
    try:
        if json.loads(marker.read_text()) == want:
            return
    except (OSError, ValueError):
        pass
    print(f"tekto IDE: downloading the editor and terminal (Monaco, xterm.js; ~15 MB, once) into {VENDOR}", flush=True)
    tmp = Path(tempfile.mkdtemp(prefix="tekto-ide-"))
    try:
        for name, ver, picks in PACKAGES:
            meta = json.loads(http_get(f"https://registry.npmjs.org/{name}/{ver}"))
            dist = meta["dist"]
            data = http_get(dist["tarball"])
            algo, _, b64 = dist["integrity"].partition("-")
            if algo != "sha512" or base64.b64encode(hashlib.sha512(data).digest()).decode() != b64:
                raise RuntimeError(f"{name} {ver}: the download does not match npm's checksum")
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
                for m in tar.getmembers():
                    if not m.isfile() or ".." in Path(m.name).parts or m.name.startswith("/"):
                        continue
                    for src, dst in picks:
                        if m.name == src or (src.endswith("/") and m.name.startswith(src)):
                            out = tmp / dst / m.name[len(src):] if src.endswith("/") else tmp / dst
                            out.parent.mkdir(parents=True, exist_ok=True)
                            out.write_bytes(tar.extractfile(m).read())
            print(f"  {name} {ver} ✓", flush=True)
        (tmp / "versions.json").write_text(json.dumps(want))
        if VENDOR.exists():
            shutil.rmtree(VENDOR)
        VENDOR.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp), VENDOR)
    except (urllib.error.URLError, OSError, ValueError, KeyError, RuntimeError, tarfile.TarError) as e:
        shutil.rmtree(tmp, ignore_errors=True)
        sys.exit(f"tekto IDE: could not download the editor ({e}). It needs the internet once.")


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": f"tekto/{T.VERSION}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


# ════════════════════════════════════════════════════════════════════════ terminals
class WebSocket:
    """The server side of RFC 6455, enough for a terminal: text and binary frames, ping, close."""

    def __init__(self, sock: socket.socket):
        self.sock, self.lock, self.closed = sock, threading.Lock(), False

    def send(self, data: bytes | str, op: int | None = None):
        if isinstance(data, str):
            data, op = data.encode(), op or 1
        op = op or 2
        n = len(data)
        head = bytes([0x80 | op]) + (bytes([n]) if n < 126 else
                                      struct.pack("!BH", 126, n) if n < 65536 else struct.pack("!BQ", 127, n))
        with self.lock:
            if self.closed:
                return
            try:
                self.sock.sendall(head + data)
            except OSError:
                self.closed = True

    def _exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError
            buf += chunk
        return buf

    def recv(self) -> tuple[int, bytes]:
        """The next message (text 1 or binary 2); (8, b"") when the other side closes."""
        parts, first_op = [], None
        while True:
            b0, b1 = self._exact(2)
            op, n = b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._exact(8))[0]
            if n > 16 << 20:
                raise ConnectionError("frame too large")
            mask = self._exact(4) if b1 & 0x80 else b"\0\0\0\0"
            data = bytes(c ^ mask[i % 4] for i, c in enumerate(self._exact(n))) if b1 & 0x80 else self._exact(n)
            if op == 8:
                self.send(b"", 8)
                return 8, b""
            if op == 9:
                self.send(data, 10)
                continue
            if op == 10:
                continue
            if op in (1, 2):
                first_op = op
            parts.append(data)
            if b0 & 0x80:
                return first_op or 2, b"".join(parts)


class Term:
    """A program in a pseudo-terminal (tekto, or a shell). It outlives the browser tab: a reloaded page
    reattaches and gets the recent output again."""

    def __init__(self, tid: str, kind: str, argv: list[str], cwd: Path, cols: int, rows: int):
        self.id, self.kind, self.argv = tid, kind, argv
        env = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor", "TEKTO_IDE": "1"}
        env.pop("NO_COLOR", None)
        pid, fd = os.forkpty()
        if pid == 0:                                    # the child: becomes the program
            try:
                os.chdir(cwd)
                os.execvpe(argv[0], argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.buf = bytearray()
        self.clients: set[WebSocket] = set()
        self.lock = threading.Lock()
        self.alive, self.code = True, None
        self.started = time.time()
        self.resize(cols, rows)
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        while True:
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                break
            if not data:
                break
            with self.lock:
                self.buf += data
                if len(self.buf) > SCROLLBACK:
                    del self.buf[:len(self.buf) - SCROLLBACK]
                clients = list(self.clients)
            for c in clients:
                c.send(data)
        try:
            _, status = os.waitpid(self.pid, 0)
            self.code = os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            pass
        self.alive = False
        try:
            os.close(self.fd)
        except OSError:
            pass
        with self.lock:
            clients = list(self.clients)
        for c in clients:
            c.send(json.dumps({"t": "exit", "code": self.code}))

    def attach(self, ws: WebSocket):
        with self.lock:
            ws.send(bytes(self.buf))
            self.clients.add(ws)
        if not self.alive:
            ws.send(json.dumps({"t": "exit", "code": self.code}))

    def detach(self, ws: WebSocket):
        with self.lock:
            self.clients.discard(ws)

    def write(self, data: bytes):
        if self.alive:
            try:
                os.write(self.fd, data)
            except OSError:
                pass

    def resize(self, cols: int, rows: int):
        if self.alive and cols > 0 and rows > 0:
            try:
                fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", min(rows, 1000), min(cols, 1000), 0, 0))
            except OSError:
                pass

    def stop(self):
        """SIGHUP first: tekto then exits cleanly (and stops the model server if it was the last user)."""
        if not self.alive:
            return
        for sig, wait in ((signal.SIGHUP, 5.0), (signal.SIGTERM, 2.0), (signal.SIGKILL, 1.0)):
            try:
                os.killpg(self.pid, sig)
            except OSError:
                return
            end = time.time() + wait
            while self.alive and time.time() < end:
                time.sleep(0.05)
            if not self.alive:
                return


# ════════════════════════════════════════════════════════════════════════ the IDE's state
class Ide:
    def __init__(self, root: Path, port: int):
        self.root = root.resolve()
        self.port = port
        self.token = secrets.token_urlsafe(24)
        self.terms: dict[str, Term] = {}
        self.terms_lock = threading.Lock()
        self.server_job: subprocess.Popen | None = None

    # ---- paths: the project, plus tekto's own settings, memory and config.env
    def allowed(self, p: Path) -> bool:
        p = p.resolve()
        if p == CONFIG_ENV.resolve():
            return True
        return any(p == r or r in p.parents for r in (self.root, T.CONF.resolve(), T.MEMORY_ROOT.resolve()))

    def path(self, s: str) -> Path:
        q = Path(os.path.expanduser(s or "."))
        p = (q if q.is_absolute() else self.root / q).resolve()
        if not self.allowed(p):
            raise PermissionError(f"{s} is outside the project and tekto's settings")
        return p

    def rel(self, p: Path) -> str:
        try:
            return str(p.resolve().relative_to(self.root)) or "."
        except ValueError:
            return str(p)

    # ---- profile: how the tekto terminal starts
    def profile(self) -> dict:
        try:
            d = json.loads(PROFILE.read_text())
        except (OSError, ValueError):
            d = {}
        return {**DEFAULT_PROFILE, **{k: v for k, v in d.items() if k in DEFAULT_PROFILE}}

    def tekto_argv(self) -> list[str]:
        p = self.profile()
        a = [sys.executable, str(T.HOME_DIR / "tekto.py")]
        if p["mode"] in ("ask", "accept-edits", "yolo"):
            a += ["--mode", p["mode"]]
        if p["plan"]:
            a.append("--plan")
        if p["effort"] == "off":
            a.append("--no-think")
        elif p["effort"] in ("low", "high", "xhigh"):
            a += ["--effort", p["effort"]]
        if p["web"] in ("ask", "auto", "off"):
            a += ["--web", p["web"]]
        for key, flag in (("memory", "--no-memory"), ("check", "--no-check"), ("hooks", "--no-hooks"), ("mcp", "--no-mcp")):
            if not p[key]:
                a.append(flag)
        if p["showBrowser"]:
            a.append("--show-browser")
        if p["continue"]:
            a.append("-c")
        return a

    def term(self, tid: str, kind: str, cols: int, rows: int, restart: bool = False) -> Term:
        with self.terms_lock:
            t = self.terms.get(tid)
            if t and restart:
                threading.Thread(target=t.stop, daemon=True).start()
                t = None
            if not t:
                argv = self.tekto_argv() if kind == "tekto" else [os.environ.get("SHELL") or "/bin/bash"]
                t = self.terms[tid] = Term(tid, kind, argv, self.root, cols, rows)
            return t

    def stop_all(self):
        for t in list(self.terms.values()):
            t.stop()


# ════════════════════════════════════════════════════════════════════════ the API
def read_json(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_text())
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def settings_targets(ide: Ide) -> dict[str, Path]:
    root = T.project_root(ide.root)
    return {"global": T.CONF / "settings.json", "project": root / ".tekto" / "settings.json", "mcp": root / ".mcp.json"}


def config_env() -> dict:
    vals, notes = {}, {}
    try:
        for line in CONFIG_ENV.read_text().splitlines():
            m = re.match(r"^([A-Z_]+)=(\"[^\"]*\"|\S*)\s*(?:#\s*(.*))?$", line)
            if m and m.group(1) in CONFIG_KEYS:
                vals[m.group(1)] = m.group(2).strip('"')
                notes[m.group(1)] = m.group(3) or ""
    except OSError:
        pass
    return {"path": str(CONFIG_ENV), "exists": CONFIG_ENV.is_file(), "values": vals, "notes": notes}


def write_config_env(values: dict):
    text = CONFIG_ENV.read_text()
    for k, v in values.items():
        v = str(v).strip()
        if k not in CONFIG_KEYS or not re.fullmatch(CONFIG_KEYS[k], v):
            raise ValueError(f"{k}={v!r} is not a valid value")   # config.env is sourced by bash: no free text
        pat = re.compile(rf"^({k}=)(\"[^\"]*\"|\S*)(.*)$", re.M)
        if pat.search(text):
            text = pat.sub(lambda m: m.group(1) + v + m.group(3), text, count=1)
        else:
            text = text.rstrip("\n") + f"\n{k}={v}\n"
    CONFIG_ENV.write_text(text)


def model_server_status() -> dict:
    url = T.DEFAULT_URL
    out = {"url": url, "up": False}
    try:
        with urllib.request.urlopen(url + "/v1/models", timeout=2) as r:
            m = json.load(r).get("data") or []
        out.update(up=True, model=m[0]["id"] if m else "")
        try:
            with urllib.request.urlopen(url + "/health", timeout=2) as r:
                h = json.load(r)
            out["backend"] = "strata" if isinstance(h, dict) and h.get("service") == "strata" else "llama.cpp"
        except (urllib.error.URLError, OSError, ValueError):
            pass
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError):
        pass
    return out


def git(ide: Ide, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ide.root, capture_output=True, timeout=20)


class Handler(BaseHTTPRequestHandler):
    server_version = f"tekto-ide/{T.VERSION}"
    ide: Ide

    def log_message(self, *a):
        pass

    # ---- security: only this machine, only this page
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{self.ide.port}", f"localhost:{self.ide.port}")

    def _origin_ok(self) -> bool:
        o = self.headers.get("Origin")
        return o is None or o in (f"http://127.0.0.1:{self.ide.port}", f"http://localhost:{self.ide.port}")

    def _authed(self) -> bool:
        c = http.cookies.SimpleCookie(self.headers.get("Cookie") or "")
        tok = c.get("tekto_ide")
        return bool(tok) and secrets.compare_digest(tok.value, self.ide.token)

    def _send(self, code: int, body: bytes, ctype: str, headers: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200):
        self._send(code, json.dumps(data, default=str).encode(), "application/json")

    def _error(self, code: int, msg: str):
        self._json({"error": msg}, code)

    # ---- GET
    def do_GET(self):
        if not self._host_ok():
            return self._send(403, b"wrong host", "text/plain")
        u = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        if u.path == "/" and "token" in q:               # the link tekto printed: set the cookie, drop the token
            if not secrets.compare_digest(q["token"], self.ide.token):
                return self._send(403, b"wrong token: open the link tekto --ide printed", "text/plain")
            return self._send(303, b"", "text/plain", {
                "Location": "/", "Set-Cookie": f"tekto_ide={self.ide.token}; HttpOnly; SameSite=Strict; Path=/"})
        if not self._authed():
            return self._send(403, b"open the link that tekto --ide printed (it carries the access token)", "text/plain")
        if u.path.startswith("/ws/term"):
            return self._websocket(q)
        if u.path.startswith("/api/"):
            try:
                return self._api_get(u.path, q)
            except PermissionError as e:
                return self._error(403, str(e))
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                return self._error(400, str(e))
        return self._static(u.path)

    def _static(self, path: str):
        if path == "/":
            path = "/index.html"
        base = VENDOR if path.startswith("/vendor/") else STATIC
        rel = path[len("/vendor/"):] if base is VENDOR else path.lstrip("/")
        f = (base / rel).resolve()
        if base.resolve() not in f.parents or not f.is_file():
            return self._send(404, b"not found", "text/plain")
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        cache = "max-age=86400" if base is VENDOR else "no-cache"
        self._send(200, f.read_bytes(), ctype, {"Cache-Control": cache})

    def _api_get(self, path: str, q: dict):
        ide = self.ide
        if path == "/api/info":
            br = git(ide, "rev-parse", "--abbrev-ref", "HEAD")
            return self._json({"root": str(ide.root), "name": ide.root.name, "version": T.VERSION,
                               "branch": br.stdout.decode().strip() if br.returncode == 0 else "",
                               "home": str(Path.home())})
        if path == "/api/tree":
            p = ide.path(q.get("path", "."))
            items = []
            for c in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower())):
                if c.name in (".git", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"):
                    continue
                try:
                    st = c.stat()
                except OSError:
                    continue
                items.append({"name": c.name, "path": ide.rel(c) if ide.root in c.resolve().parents or c == ide.root
                              else str(c), "dir": c.is_dir(), "size": st.st_size, "mtime": st.st_mtime})
            return self._json({"path": ide.rel(p), "items": items[:3000]})
        if path == "/api/file":
            p = ide.path(q.get("path", ""))
            if not p.is_file():
                return self._error(404, f"{q.get('path')} does not exist")
            st = p.stat()
            if st.st_size > MAX_FILE:
                return self._json({"path": q["path"], "binary": True, "reason": f"{st.st_size >> 20} MB is too big",
                                   "mtime": st.st_mtime})
            data = p.read_bytes()
            if b"\0" in data[:8000]:
                return self._json({"path": q["path"], "binary": True, "reason": "binary file", "mtime": st.st_mtime})
            return self._json({"path": q["path"], "abs": str(p), "text": data.decode("utf-8", "replace"),
                               "mtime": st.st_mtime})
        if path == "/api/git":
            r = git(ide, "status", "--porcelain=v1", "-z", "--untracked-files=all")
            files = {}
            if r.returncode == 0:
                top = Path(git(ide, "rev-parse", "--show-toplevel").stdout.decode().strip() or ide.root)
                entries = r.stdout.decode(errors="replace").split("\0")
                i = 0
                while i < len(entries):
                    e = entries[i]
                    if len(e) > 3:
                        code, name = e[:2], e[3:]
                        if code[0] in "RC":
                            i += 1                      # the old name follows
                        files[ide.rel(top / name)] = "?" if code == "??" else (code[1].strip() or code[0])
                    i += 1
            return self._json({"repo": r.returncode == 0, "files": files})
        if path == "/api/git/head":
            p = ide.path(q.get("path", ""))
            top = Path(git(ide, "rev-parse", "--show-toplevel").stdout.decode().strip() or ide.root)
            r = git(ide, "show", f"HEAD:{p.relative_to(top.resolve())}")
            return self._json({"text": r.stdout.decode("utf-8", "replace") if r.returncode == 0 else "",
                               "exists": r.returncode == 0})
        if path == "/api/files":                        # for quick open (Ctrl+P)
            rg = shutil.which("rg")
            if rg:
                r = subprocess.run([rg, "--files", "--hidden", "-g", "!.git"], cwd=ide.root, capture_output=True,
                                   text=True, errors="replace", timeout=30)
                files = r.stdout.splitlines()
            else:
                files = [ide.rel(f) for f in T.walk(ide.root)]
            return self._json({"files": sorted(files)[:50000]})
        if path == "/api/search":
            return self._json(search(ide, q.get("q", ""), q.get("regex") == "1", q.get("case") == "1"))
        if path == "/api/settings":
            files = {}
            for k, p in settings_targets(ide).items():
                files[k] = {"path": str(p), "exists": p.is_file(), "data": read_json(p) or {}}
            mem = T.Memory(ide.root)
            memories = [{k: str(v) if k == "path" else v for k, v in e.items() if k != "body"} for e in mem.entries()]
            root = T.project_root(ide.root)
            instr = [{"path": str(root / n), "exists": (root / n).is_file()} for n in ("AGENTS.md", "TEKTO.md", "CLAUDE.md")]
            instr.append({"path": str(T.CONF / "AGENTS.md"), "exists": (T.CONF / "AGENTS.md").is_file(), "global": True})
            return self._json({"profile": ide.profile(), "files": files, "config": config_env(),
                               "memories": memories, "instructions": instr,
                               "hookEvents": list(T.HOOK_EVENTS), "argv": ide.tekto_argv()[2:]})
        if path == "/api/server":
            st = model_server_status()
            st["busy"] = bool(ide.server_job and ide.server_job.poll() is None)
            return self._json(st)
        if path == "/api/terms":
            return self._json([{"id": t.id, "kind": t.kind, "alive": t.alive} for t in ide.terms.values()])
        return self._error(404, "no such API")

    # ---- POST
    def do_POST(self):
        if not self._host_ok() or not self._origin_ok() or not self._authed() or self.headers.get("X-Tekto") != "1":
            return self._send(403, b"forbidden", "text/plain")
        n = int(self.headers.get("Content-Length") or 0)
        if n > 64 << 20:
            return self._error(413, "too large")
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            return self._api_post(urllib.parse.urlsplit(self.path).path, body)
        except PermissionError as e:
            return self._error(403, str(e))
        except FileExistsError as e:
            return self._error(409, f"{e.filename or e} exists already")
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as e:
            return self._error(400, str(e))

    def _api_post(self, path: str, b: dict):
        ide = self.ide
        if path == "/api/file":                          # save
            p = ide.path(b["path"])
            if p.is_file() and b.get("mtime") and not b.get("force") and abs(p.stat().st_mtime - float(b["mtime"])) > 1e-3:
                return self._json({"conflict": True, "mtime": p.stat().st_mtime}, 409)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(b["text"])
            return self._json({"ok": True, "mtime": p.stat().st_mtime})
        if path == "/api/fs":
            op, p = b.get("op"), ide.path(b["path"])
            if p == ide.root:
                raise PermissionError("not the project folder itself")
            if op == "create":
                if p.exists():
                    raise FileExistsError(b["path"])
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("")
            elif op == "mkdir":
                p.mkdir(parents=True, exist_ok=False)
            elif op == "rename":
                to = ide.path(b["to"])
                if to.exists():
                    raise FileExistsError(b["to"])
                to.parent.mkdir(parents=True, exist_ok=True)
                p.rename(to)
            elif op == "delete":
                shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
            else:
                raise ValueError(f"unknown op {op}")
            return self._json({"ok": True})
        if path == "/api/stat":                         # what changed on disk (tekto's edits show up live)
            files, dirs = {}, {}
            for s in b.get("files") or []:
                try:
                    files[s] = ide.path(s).stat().st_mtime
                except (OSError, PermissionError):
                    files[s] = None
            for s in b.get("dirs") or []:
                try:
                    d = ide.path(s)
                    dirs[s] = hashlib.md5("|".join(sorted(f"{c.name}:{c.is_dir()}" for c in d.iterdir())).encode()
                                          ).hexdigest()[:12]
                except (OSError, PermissionError):
                    dirs[s] = None
            return self._json({"files": files, "dirs": dirs})
        if path == "/api/settings":
            which, data = b["which"], b["data"]
            if not isinstance(data, dict):
                raise ValueError("settings must be a JSON object")
            p = settings_targets(ide)[which]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            return self._json({"ok": True, "path": str(p)})
        if path == "/api/profile":
            prof = {k: b[k] for k in DEFAULT_PROFILE if k in b}
            PROFILE.parent.mkdir(parents=True, exist_ok=True)
            PROFILE.write_text(json.dumps({**ide.profile(), **prof}, indent=2) + "\n")
            return self._json({"ok": True, "argv": ide.tekto_argv()[2:]})
        if path == "/api/config":
            write_config_env(b.get("values") or {})
            return self._json({"ok": True, "config": config_env()})
        if path == "/api/server":
            action = b.get("action")
            if action not in ("start", "stop"):
                raise ValueError("start or stop")
            if ide.server_job and ide.server_job.poll() is None:
                return self._error(409, "the server is already starting or stopping")
            ide.server_job = subprocess.Popen([sys.executable, str(T.HOME_DIR / "tekto.py"), "--server", action],
                                              cwd=T.HOME_DIR, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                              stderr=subprocess.DEVNULL, start_new_session=True)
            return self._json({"ok": True})
        if path == "/api/memory/delete":
            mem = T.Memory(ide.root)
            e = mem.find(b["name"], b.get("scope"))
            if not e:
                raise ValueError(f"no memory named {b['name']}")
            mem.delete(e)
            return self._json({"ok": True})
        if path == "/api/term/restart":
            t = ide.term(b["id"], b.get("kind", "tekto"), int(b.get("cols", 100)), int(b.get("rows", 30)), restart=True)
            return self._json({"ok": True, "id": t.id})
        if path == "/api/term/close":
            t = ide.terms.pop(b["id"], None)
            if t:
                threading.Thread(target=t.stop, daemon=True).start()
            return self._json({"ok": True})
        return self._error(404, "no such API")

    # ---- the terminal's WebSocket
    def _websocket(self, q: dict):
        if not self._origin_ok() or not self.headers.get("Origin"):
            return self._send(403, b"bad origin", "text/plain")
        key = self.headers.get("Sec-WebSocket-Key")
        if not key or (self.headers.get("Upgrade") or "").lower() != "websocket":
            return self._send(400, b"websocket only", "text/plain")
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        ws = WebSocket(self.connection)
        tid = re.sub(r"[^\w-]", "", q.get("id", "tekto"))[:40] or "tekto"
        kind = "tekto" if q.get("kind", "tekto") == "tekto" else "shell"
        t = self.ide.term(tid, kind, int(q.get("cols") or 100), int(q.get("rows") or 30))
        t.attach(ws)
        try:
            while True:
                op, data = ws.recv()
                if op == 8:
                    break
                if op == 2:
                    t.write(data)
                    continue
                msg = json.loads(data)
                if msg.get("t") == "in":
                    t.write(msg.get("d", "").encode())
                elif msg.get("t") == "resize":
                    t.resize(int(msg.get("cols", 0)), int(msg.get("rows", 0)))
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            t.detach(ws)
            ws.closed = True


def search(ide: Ide, query: str, regex: bool, case: bool) -> dict:
    if not query:
        return {"hits": []}
    hits = []
    rg = shutil.which("rg")
    if rg:
        cmd = [rg, "--json", "--max-count", "50", "--max-columns", "300"] + ([] if regex else ["-F"]) + \
              ([] if case else ["-i"]) + ["-e", query, "."]
        r = subprocess.run(cmd, cwd=ide.root, capture_output=True, text=True, errors="replace", timeout=30)
        for line in r.stdout.splitlines():
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get("type") == "match":
                d = m["data"]
                hits.append({"path": d["path"].get("text", "").removeprefix("./"), "line": d["line_number"],
                             "text": (d["lines"].get("text") or "").rstrip("\n")[:300]})
                if len(hits) >= 1000:
                    break
    else:
        rx = re.compile(query if regex else re.escape(query), 0 if case else re.I)
        for f in T.walk(ide.root):
            try:
                for i, l in enumerate(f.read_text(errors="ignore").splitlines(), 1):
                    if rx.search(l):
                        hits.append({"path": ide.rel(f), "line": i, "text": l[:300]})
            except OSError:
                pass
            if len(hits) >= 1000:
                break
    return {"hits": hits, "more": len(hits) >= 1000}


# ════════════════════════════════════════════════════════════════════════ main
def run(root: Path, port: int = 8765, open_browser: bool = True):
    ensure_vendor()
    if not (STATIC / "index.html").is_file():
        sys.exit(f"tekto IDE: {STATIC / 'index.html'} is missing")
    ide = Ide(root, port)
    handler = type("H", (Handler,), {"ide": ide})
    for p in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", p), handler)
            break
        except OSError:
            continue
    else:
        sys.exit(f"tekto IDE: no free port from {port} to {port + 19}")
    ide.port = p
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{p}/?token={ide.token}"
    print(f"tekto IDE for {ide.root}\n  {url}\n  (Ctrl-C stops the IDE and its terminals)", flush=True)
    if open_browser:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    if T.Server(T.DEFAULT_URL, None).is_local() and T.RUN_SH.is_file():
        T.register_client()          # the model server stays up while the IDE is open, even when tekto restarts
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.set())
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        while not stop.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    print("\ntekto IDE: stopping…")
    httpd.shutdown()
    ide.stop_all()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="tekto IDE")
    ap.add_argument("folder", nargs="?", default=".")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args()
    run(Path(a.folder), a.port, not a.no_open)
