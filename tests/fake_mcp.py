"""A small MCP server over stdio for the tests: three tools, paginated tools/list, one tool that fails."""
import json
import os
import sys

TOOLS = [
    {"name": "echo", "description": "Echo text back.", "annotations": {"readOnlyHint": True},
     "inputSchema": {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object",
                     "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "write_note", "description": "Save a note.",
     "inputSchema": {"type": "object", "properties": {"note": {"type": "string"}}}},
    {"name": "boom", "description": "Always fails.", "inputSchema": {"type": "object", "properties": {}}},
]
print("a log line on stdout before any JSON", flush=True)        # servers do this; the client must skip it
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    method, rid = m["method"], m["id"]
    if method == "initialize":
        res = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        res = {"tools": TOOLS[2:]} if m.get("params", {}).get("cursor") else {"tools": TOOLS[:2], "nextCursor": "p2"}
    elif method == "tools/call":
        name, args = m["params"]["name"], m["params"]["arguments"]
        if name == "echo":
            res = {"content": [{"type": "text", "text": f"echo: {args['text']} ({os.environ.get('FAKE_MCP_ENV', '')})"}]}
        elif name == "write_note":
            res = {"content": [], "structuredContent": {"saved": args.get("note")}}
        else:
            res = {"content": [{"type": "text", "text": "it broke"}], "isError": True}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "no such method"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": res}), flush=True)
