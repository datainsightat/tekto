"""The IDE's server: who may use it, which files it may touch, the API, and a terminal over WebSocket."""
import base64
import http.client
import json
import os
import shutil
import socket
import struct
import tempfile
import threading
import time
import unittest
import warnings
from http.server import ThreadingHTTPServer
from pathlib import Path

from support import HOME, tekto  # noqa: F401  (support first: it isolates tekto's folders)

import tekto_ide as I

# Python 3.12+ warns about forkpty in a threaded process. The IDE's child only calls chdir and exec, which is safe.
warnings.filterwarnings("ignore", "This process .* is multi-threaded, use of forkpty", DeprecationWarning)


class IdeCase(unittest.TestCase):
    def setUp(self):
        self.proj = Path(tempfile.mkdtemp(prefix="ide-", dir=HOME)).resolve()
        (self.proj / ".git").mkdir()
        (self.proj / "src").mkdir()
        (self.proj / "src/app.py").write_text("print('hi')\n")
        self.config = self.proj.parent / f"{self.proj.name}-config.env"   # never the real config.env
        self.config.write_text('PORT=8080   # the port\nBACKEND=auto\n')
        self._config, I.CONFIG_ENV = I.CONFIG_ENV, self.config
        self.ide = I.Ide(self.proj, 0)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), type("H", (I.Handler,), {"ide": self.ide}))
        self.httpd.daemon_threads = True
        self.ide.port = self.port = self.httpd.server_port
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()
        self.host = f"127.0.0.1:{self.port}"
        self.cookie = f"tekto_ide={self.ide.token}"

    def tearDown(self):
        self.ide.stop_all()
        self.httpd.shutdown()
        self.httpd.server_close()
        I.CONFIG_ENV = self._config
        shutil.rmtree(self.proj, ignore_errors=True)
        self.config.unlink(missing_ok=True)

    def request(self, method, path, body=None, host=None, cookie=True, origin=None, tekto_header=True, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": host or self.host, **(headers or {})}
        if cookie:
            h["Cookie"] = self.cookie
        if origin:
            h["Origin"] = origin
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
            if tekto_header:
                h["X-Tekto"] = "1"
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            out = json.loads(raw)
        except ValueError:
            out = raw.decode(errors="replace")
        return r.status, out, r

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body, **kw):
        return self.request("POST", path, body, **kw)


class Access(IdeCase):
    def test_the_token_link_sets_a_cookie(self):
        code, _, r = self.get(f"/?token={self.ide.token}", cookie=False)
        self.assertEqual(code, 303)
        self.assertEqual(r.getheader("Location"), "/")
        cookie = r.getheader("Set-Cookie")
        self.assertIn(self.ide.token, cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)

    def test_without_the_token_nothing_works(self):
        self.assertEqual(self.get("/?token=wrong", cookie=False)[0], 403)
        self.assertEqual(self.get("/api/info", cookie=False)[0], 403)
        self.assertEqual(self.get("/", cookie=False)[0], 403)
        self.assertEqual(self.post("/api/file", {"path": "x", "text": ""}, cookie=False)[0], 403)

    def test_other_host_names_are_refused(self):
        """DNS rebinding: a web site whose name points at 127.0.0.1 still sends its own Host header."""
        self.assertEqual(self.get("/api/info", host=f"evil.example:{self.port}")[0], 403)
        self.assertEqual(self.get("/api/info", host=f"localhost:{self.port}")[0], 200)

    def test_posts_need_the_header_and_our_origin(self):
        body = {"path": "new.txt", "text": "x"}
        self.assertEqual(self.post("/api/file", body, tekto_header=False)[0], 403)
        self.assertEqual(self.post("/api/file", body, origin="http://evil.example")[0], 403)
        self.assertEqual(self.post("/api/file", body, origin=f"http://{self.host}")[0], 200)
        self.assertEqual((self.proj / "new.txt").read_text(), "x")

    def test_the_page_and_its_files(self):
        code, page, _ = self.get("/")
        self.assertEqual(code, 200)
        self.assertIn("app.js", page)
        self.assertEqual(self.get("/app.css")[0], 200)
        self.assertEqual(self.get("/../tekto.py")[0], 404)
        self.assertEqual(self.get("/%2e%2e/tekto.py")[0], 404)
        self.assertEqual(self.get("/vendor/../../tekto.py")[0], 404)


class Files(IdeCase):
    def test_read_inside_the_project_only(self):
        code, f, _ = self.get("/api/file?path=src/app.py")
        self.assertEqual((code, f["text"]), (200, "print('hi')\n"))
        for p in ("../outside.txt", "/etc/passwd", "~/.bashrc", "src/../../x"):
            self.assertEqual(self.get(f"/api/file?path={p}")[0], 403, p)

    def test_symlinks_out_of_the_project_are_refused(self):
        (self.proj / "link").symlink_to("/etc")
        self.assertEqual(self.get("/api/file?path=link/hostname")[0], 403)

    def test_tekto_settings_are_reachable(self):
        tekto.CONF.mkdir(parents=True, exist_ok=True)
        (tekto.CONF / "AGENTS.md").write_text("be brief\n")
        code, f, _ = self.get(f"/api/file?path={tekto.CONF / 'AGENTS.md'}")
        self.assertEqual((code, f["text"]), (200, "be brief\n"))

    def test_save_detects_conflicts(self):
        _, f, _ = self.get("/api/file?path=src/app.py")
        p = self.proj / "src/app.py"
        p.write_text("changed by tekto\n")
        os.utime(p, (time.time(), f["mtime"] + 5))
        code, r, _ = self.post("/api/file", {"path": "src/app.py", "text": "mine\n", "mtime": f["mtime"]})
        self.assertEqual(code, 409)
        self.assertTrue(r["conflict"])
        self.assertEqual(p.read_text(), "changed by tekto\n")
        self.assertEqual(self.post("/api/file", {"path": "src/app.py", "text": "mine\n", "force": True})[0], 200)
        self.assertEqual(p.read_text(), "mine\n")

    def test_create_rename_delete(self):
        self.assertEqual(self.post("/api/fs", {"op": "create", "path": "a/b.txt"})[0], 200)
        self.assertEqual(self.post("/api/fs", {"op": "create", "path": "a/b.txt"})[0], 409)
        self.assertEqual(self.post("/api/fs", {"op": "rename", "path": "a/b.txt", "to": "a/c.txt"})[0], 200)
        self.assertTrue((self.proj / "a/c.txt").exists())
        self.assertEqual(self.post("/api/fs", {"op": "rename", "path": "a/c.txt", "to": "../c.txt"})[0], 403)
        self.assertEqual(self.post("/api/fs", {"op": "delete", "path": "a"})[0], 200)
        self.assertFalse((self.proj / "a").exists())
        self.assertEqual(self.post("/api/fs", {"op": "delete", "path": "."})[0], 403)
        self.assertTrue(self.proj.exists())

    def test_tree_hides_git(self):
        _, t, _ = self.get("/api/tree?path=.")
        self.assertEqual([i["name"] for i in t["items"]], ["src"])

    def test_stat_for_live_reload(self):
        _, r, _ = self.post("/api/stat", {"files": ["src/app.py", "gone.txt", "/etc/passwd"], "dirs": ["src"]})
        self.assertIsInstance(r["files"]["src/app.py"], float)
        self.assertIsNone(r["files"]["gone.txt"])
        self.assertIsNone(r["files"]["/etc/passwd"])
        self.assertTrue(r["dirs"]["src"])

    def test_search(self):
        _, r, _ = self.get("/api/search?q=print")
        self.assertIn("src/app.py", json.dumps(r))


class Settings(IdeCase):
    def test_settings_go_to_the_chosen_file(self):
        data = {"checks": [{"files": "*.py", "run": "ruff check {file}"}]}
        self.assertEqual(self.post("/api/settings", {"which": "project", "data": data})[0], 200)
        self.assertEqual(json.loads((self.proj / ".tekto/settings.json").read_text()), data)
        _, s, _ = self.get("/api/settings")
        self.assertEqual(s["files"]["project"]["data"], data)
        self.assertEqual(self.post("/api/settings", {"which": "project", "data": [1]})[0], 400)
        self.assertEqual(self.post("/api/settings", {"which": "/etc/x", "data": {}})[0], 400)

    def test_config_env_accepts_only_valid_values(self):
        before = self.config.read_text()
        for bad in ({"PORT": "80 80"}, {"PORT": "8080\nEVIL=1"}, {"BACKEND": "$(id)"}, {"UNKNOWN": "1"}):
            self.assertEqual(self.post("/api/config", {"values": bad})[0], 400, bad)
        self.assertEqual(self.config.read_text(), before)
        code, r, _ = self.post("/api/config", {"values": {"PORT": "8081", "CTX": "16384"}})
        self.assertEqual(code, 200)
        self.assertEqual(self.config.read_text(), "PORT=8081   # the port\nBACKEND=auto\nCTX=16384\n")
        self.assertEqual(r["config"]["values"]["PORT"], "8081")

    def test_profile_sets_the_command_line(self):
        _, r, _ = self.post("/api/profile", {"mode": "yolo", "plan": True, "effort": "off", "mcp": False,
                                             "continue": False, "bogus": 1})
        self.assertEqual(r["argv"], ["--mode", "yolo", "--plan", "--no-think", "--web", "ask", "--no-mcp"])
        self.assertNotIn("bogus", json.loads(I.PROFILE.read_text()))
        I.PROFILE.unlink()


class Terminal(IdeCase):
    def ws(self, origin=True):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        lines = [f"GET /ws/term?id=t1&kind=shell&cols=80&rows=24 HTTP/1.1", f"Host: {self.host}",
                 f"Cookie: {self.cookie}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        if origin:
            lines.append(f"Origin: http://{self.host}")
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += s.recv(1)
        return s, head.decode()

    @staticmethod
    def send(s, text: str):
        data, mask = text.encode(), os.urandom(4)
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else struct.pack("!BH", 0x80 | 126, n))
        s.sendall(head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))

    @staticmethod
    def recv(s) -> bytes:
        b0, b1 = s.recv(2, socket.MSG_WAITALL)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack("!H", s.recv(2, socket.MSG_WAITALL))[0]
        elif n == 127:
            n = struct.unpack("!Q", s.recv(8, socket.MSG_WAITALL))[0]
        return s.recv(n, socket.MSG_WAITALL) if n else b""

    def test_websocket_needs_our_origin(self):
        s, head = self.ws(origin=False)
        s.close()
        self.assertIn(" 403 ", head.split("\r\n")[0])

    def test_a_shell_runs_and_answers(self):
        old = os.environ.get("SHELL")
        os.environ["SHELL"] = "/bin/sh"
        try:
            s, head = self.ws()
            self.assertIn(" 101 ", head.split("\r\n")[0])
            self.send(s, json.dumps({"t": "in", "d": "echo hi-$((40+2))\n"}))
            out, end = b"", time.time() + 10
            while b"hi-42" not in out and time.time() < end:
                out += self.recv(s)
            self.assertIn(b"hi-42", out)
            s.close()
            self.assertIn("t1", self.ide.terms)                 # the shell outlives the connection
            s, _ = self.ws()                                     # a reloaded page gets the output again
            self.assertIn(b"hi-42", self.recv(s))
            s.close()
        finally:
            if old is None:
                os.environ.pop("SHELL", None)
            else:
                os.environ["SHELL"] = old
