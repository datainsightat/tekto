"""Shared test helpers: an isolated home, a fake model server, scripted answers.

Import this before tekto: it points tekto's data and config folders (XDG_DATA_HOME, XDG_CONFIG_HOME) at a
temporary folder, so the tests never touch your sessions, memory, settings or trusted projects.
"""
import builtins
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
HOME = Path(tempfile.mkdtemp(prefix="tekto-tests-"))
os.environ["XDG_DATA_HOME"] = str(HOME / "data")
os.environ["XDG_CONFIG_HOME"] = str(HOME / "conf")
os.environ["NO_COLOR"] = "1"
os.environ.pop("TEKTO_CHECK", None)
sys.path.insert(0, str(REPO))

import tekto  # noqa: E402  (after the environment above)

assert str(tekto.DATA).startswith(str(HOME)), "tekto was imported before tests/support.py"


class FakeModel:
    """An OpenAI-compatible chat server that answers from a script. Each step is a dict:
    {"content": "text"} and/or {"calls": [(tool name, arguments), ...]}. Every request body lands in .log."""

    def __init__(self):
        self.script: list[dict] = []
        self.log: list[dict] = []
        model = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, d):
                b = json.dumps(d).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if self.path == "/v1/models":
                    self._json({"data": [{"id": "fake"}]})
                elif self.path == "/props":
                    self._json({"default_generation_settings": {"n_ctx": 32768}})
                else:
                    self._json({"status": "ok"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                model.log.append(body)
                step = model.script.pop(0) if model.script else {"content": "(the test script is empty)"}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def ev(d):
                    self.wfile.write(b"data: " + json.dumps(d).encode() + b"\n\n")
                if step.get("content"):
                    ev({"choices": [{"delta": {"content": step["content"]}}]})
                for i, (name, args) in enumerate(step.get("calls", [])):
                    ev({"choices": [{"delta": {"tool_calls": [{"index": i, "id": f"c{len(model.log)}_{i}",
                                                                "function": {"name": name, "arguments": json.dumps(args)}}]}}]})
                ev({"choices": [{"delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 50}})
                self.wfile.write(b"data: [DONE]\n\n")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"

    def server(self) -> "tekto.Server":
        srv = tekto.Server(self.url, None)
        srv.probe(autostart=False)
        return srv

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    # what the model was sent
    def tools(self, i: int) -> list[str]:
        return sorted(t["function"]["name"] for t in self.log[i]["tools"])

    def last(self, i: int) -> dict:
        return self.log[i]["messages"][-1]


class Answers:
    """Scripted answers to tekto's questions (permission prompts, plan approval, trust)."""

    def __init__(self, *answers: str):
        self.queue = list(answers)
        self.asked: list[str] = []

    def __call__(self, prompt: str = "") -> str:
        self.asked.append(prompt)
        if not self.queue:
            raise AssertionError(f"tekto asked a question the test did not expect: {prompt!r}")
        return self.queue.pop(0)


class TektoCase(unittest.TestCase):
    """A fresh project folder (a git repo marker, cwd set to it), a fake model, quiet output, no real input()."""

    def setUp(self):
        self._cwd = os.getcwd()
        self.proj = Path(tempfile.mkdtemp(prefix="proj-", dir=HOME))
        (self.proj / ".git").mkdir()
        os.chdir(self.proj)
        self.model = FakeModel()
        self.answers = Answers()
        self._input = builtins.input
        builtins.input = self.answers
        self.out = io.StringIO()
        self._quiet = contextlib.redirect_stdout(self.out)
        self._quiet.__enter__()

    def tearDown(self):
        self._quiet.__exit__(None, None, None)
        builtins.input = self._input
        self.model.close()
        os.chdir(self._cwd)
        shutil.rmtree(self.proj, ignore_errors=True)

    def answer(self, *answers: str):
        self.answers.queue[:] = answers

    def agent(self, **kw) -> "tekto.Agent":
        kw = {"mode": "ask", "interactive": True, "use_browser": False, "memory": False, "web": "off", **kw}
        return tekto.Agent(self.model.server(), **kw)

    def write(self, rel: str, text: str) -> Path:
        p = self.proj / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def settings(self, data: dict, rel: str = ".tekto/settings.json"):
        self.write(rel, json.dumps(data))

    def tool_results(self, agent) -> list[str]:
        return [str(m.get("content")) for m in agent.messages if m.get("role") == "tool"]
