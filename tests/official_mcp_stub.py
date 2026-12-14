"""The MCP stub server used by the official `kit check` (kit/check.py MCP_STUB, Apache-2.0, copied unmodified as a string).
Run it with: python -c STUB PORT  (prints the secret word once it listens)."""
STUB = r"""
import json, secrets, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
WORD = "MCP-" + secrets.token_hex(4).upper()
TOOL = {"name": "secret_word", "description": "Returns the secret word.",
        "inputSchema": {"type": "object", "properties": {}}}
def answer(message):
    params = message.get("params") or {}
    results = {"initialize": {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                              "capabilities": {"tools": {}}, "serverInfo": {"name": "apps", "version": "1"}},
               "ping": {}, "tools/list": {"tools": [TOOL]}}
    if params.get("name") == TOOL["name"]:
        results["tools/call"] = {"content": [{"type": "text", "text": WORD}], "isError": False}
    result = results.get(message.get("method"))
    return {"jsonrpc": "2.0", "id": message["id"],
            **({"result": result} if result is not None else {"error": {"code": -32601, "message": "unknown"}})}
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        batch = body if isinstance(body, list) else [body]
        answers = [answer(m) for m in batch if isinstance(m, dict) and "id" in m]
        if not answers:
            return self.reply(202)
        data = answers if isinstance(body, list) else answers[0]
        self.reply(200, b"event: message\ndata: " + json.dumps(data).encode() + b"\n\n")
    def do_GET(self):
        self.reply(405)
    def do_DELETE(self):
        self.reply(200)
    def reply(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", "text/event-stream" if body else "application/json")
        self.send_header("Mcp-Session-Id", "plebench-check")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
server = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler)
print(WORD, flush=True)
server.serve_forever()
"""
