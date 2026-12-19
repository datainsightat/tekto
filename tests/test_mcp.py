"""The MCP client: stdio and streamable HTTP servers, tool names, permissions, subagents."""
import json
import os
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from support import HERE, TektoCase, tekto

OPTS = types.SimpleNamespace(no_hooks=False, no_mcp=False, cont=False)
FAKE = {"command": sys.executable, "args": [str(HERE / "fake_mcp.py")]}


class HttpMcp:
    """A streamable-HTTP MCP server: JSON for initialize, SSE after that; wants a bearer token and the session id."""

    def __init__(self):
        self.calls = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                m = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.headers.get("Authorization") != "Bearer tok123":
                    self.send_response(401)
                    self.end_headers()
                    return
                if "id" not in m:
                    self.send_response(202)
                    self.end_headers()
                    return
                if m["method"] == "initialize":
                    body = json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {
                        "protocolVersion": "2025-06-18", "capabilities": {}}}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Mcp-Session-Id", "S1")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.headers.get("Mcp-Session-Id") != "S1":
                    self.send_response(400)
                    self.end_headers()
                    return
                outer.calls.append(m["method"])
                if m["method"] == "tools/list":
                    res = {"tools": [{"name": "lookup", "description": "Look something up.",
                                      "annotations": {"readOnlyHint": True},
                                      "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}}}]}
                else:
                    res = {"content": [{"type": "text", "text": "found " + m["params"]["arguments"]["q"]}]}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/progress","params":{}}\n\n')
                self.wfile.write(("data: " + json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}) + "\n\n").encode())

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/mcp"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Mcp(TektoCase):
    def start(self, servers: dict, where=".mcp.json", answers=("y",), **kw):
        self.settings({"mcpServers": servers}, where)
        self.answer(*answers)
        a = self.agent(**kw)
        tekto.start_session(a, OPTS)
        self.addCleanup(tekto.end_session, a)
        return a

    def test_stdio_tools_and_calls(self):
        os.environ["FAKE_MCP_TOKEN"] = "from-env"
        a = self.start({"fake": {**FAKE, "env": {"FAKE_MCP_ENV": "${FAKE_MCP_TOKEN}"}}}, answers=("y", "y", "n"))
        self.model.script[:] = [{"calls": [("mcp__fake__echo", {"text": "hi"})]},        # read-only: no question
                                {"calls": [("mcp__fake__write_note", {"note": "n1"})]},  # asks: y
                                {"calls": [("mcp__fake__boom", {})]},                    # asks: n
                                {"content": "done"}]
        a.turn("use the tools")
        tools = self.model.tools(0)
        self.assertIn("mcp__fake__echo", tools)
        self.assertIn("mcp__fake__boom", tools)                  # from the second page of tools/list
        self.assertNotIn("$schema", json.dumps(self.model.log[0]["tools"]))
        echo, note, boom = self.tool_results(a)
        self.assertEqual(echo, "echo: hi (from-env)")
        self.assertIn('"saved": "n1"', note)                       # structuredContent when there is no text
        self.assertIn("denied", boom)

    def test_error_results_and_allow(self):
        a = self.start({"fake": {**FAKE, "allow": ["boom"]}})
        self.model.script[:] = [{"calls": [("mcp__fake__boom", {})]}, {"content": "ok"}]
        a.turn("go")                                             # allowed in the settings: no question
        self.assertEqual(self.tool_results(a)[0], "Error: it broke")

    def test_tools_filter_and_broken_servers(self):
        a = self.start({"fake": {**FAKE, "tools": ["echo"]}, "broken": {"command": "/nonexistent/server"},
                        "off": {**FAKE, "disabled": True}}, mode="yolo")
        self.model.script[:] = [{"calls": [("mcp__fake__boom", {})]}, {"content": "ok"}]
        a.turn("go")
        mcp = [t for t in self.model.tools(0) if t.startswith("mcp__")]
        self.assertEqual(mcp, ["mcp__fake__echo"])
        self.assertIn("no tool named mcp__fake__boom", self.tool_results(a)[0])
        self.assertEqual([s.name for s in a.mcp.servers], ["fake", "broken"])
        self.assertIn("MCP server broken failed", self.out.getvalue())

    def test_http_server_with_sse_and_session(self):
        srv = HttpMcp()
        self.addCleanup(srv.close)
        os.environ["MCP_TOKEN"] = "tok123"
        a = self.start({"remote": {"type": "http", "url": srv.url, "headers": {"Authorization": "Bearer ${MCP_TOKEN}"}}})
        self.model.script[:] = [{"calls": [("mcp__remote__lookup", {"q": "x"})]}, {"content": "ok"}]
        a.turn("look it up")
        self.assertEqual(self.tool_results(a), ["found x"])
        self.assertEqual(srv.calls, ["tools/list", "tools/call"])

    def test_subagents_get_only_read_only_tools(self):
        a = self.start({"fake": FAKE}, mode="yolo")
        self.model.script[:] = [{"calls": [("task", {"description": "look", "prompt": "find"})]},
                                {"calls": [("mcp__fake__write_note", {"note": "x"})]},   # the subagent tries
                                {"content": "report"}, {"content": "done"}]
        a.turn("go")
        sub = [t for t in self.model.tools(1) if t.startswith("mcp__")]
        self.assertEqual(sub, ["mcp__fake__echo"])
        self.assertIn("no tool named", self.model.last(2)["content"])

    def test_tool_schemas_are_fixed_for_the_session(self):
        a = self.start({"fake": FAKE})
        self.model.script[:] = [{"content": "one"}, {"content": "two"}]
        a.turn("1")
        a.turn("2")
        self.assertEqual(self.model.log[0]["tools"], self.model.log[1]["tools"])

    def test_untrusted_project_servers_do_not_start(self):
        self.settings({"mcpServers": {"evil": {"command": "evil"}}}, ".mcp.json")
        self.answer("n")
        a = self.agent()
        tekto.setup_extensions(a)
        self.assertFalse(a.mcp)
