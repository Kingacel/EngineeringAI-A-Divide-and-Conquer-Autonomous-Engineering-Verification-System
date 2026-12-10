"""MCP client for the task's MCP servers - HTTP goes ONLY through the official taskbridge `http` operation (plan section 3.7 / 6 phase 6).

HOW IT WORKS
    The task frame lists `mcp_servers` ({"name","url","transport":"streamable-http"}); they are reachable only from inside the task container,
    so every request is a `RemoteEnv.http(...)` call (-> taskbridge Session.http -> evaluator). There is no direct network path in this
    module. Before anything is sent the URL must be one of (or under) the task's servers - the same rule as `taskbridge.mcp_allows`.
    Lifecycle (Streamable HTTP): `initialize` (protocolVersion 2025-06-18) -> keep the `Mcp-Session-Id` response header and send it on every
    later request -> keep the `MCP-Protocol-Version` the server returned and send it too -> `notifications/initialized` -> `tools/list`
    following `nextCursor` pagination -> `tools/call`. Replies may be plain JSON or Server-Sent Events (a JSON-RPC batch reply is accepted).
    Tool errors (`isError`, JSON-RPC errors, HTTP >= 400) become bounded tool results, never exceptions that end the task. Output longer than
    `max_chars` is saved to a local file and replaced by its head + the path; requests/responses are bounded by the protocol's 10 MB.
    Large catalogues (a task catalogue can hold hundreds of tools, ~500 KB) are NOT dumped into the model's context: when the schemas exceed
    `max_inline_chars` two meta tools (`..._search`, `..._call`) are registered instead and return exact tool names/descriptions/schemas on demand.
    A stdio transport exists for LOCAL development/tests only and must be enabled explicitly (`allow_stdio=True`); the PLE handler never does.
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import urllib.parse
from pathlib import Path

from engineering_agent.agent.tools import Tool

from .remote import RemoteEnv, RemoteError

PROTOCOL_VERSION = "2025-06-18"
MAX_HTTP_BYTES = 10_000_000


class McpError(Exception):
    pass


def mcp_allows(url: str, servers: list) -> bool:
    """Same rule as the official taskbridge/evaluator: exactly a server URL, or a path/query under one; no dot segments, encoded slashes, ';'."""
    try:
        path = urllib.parse.urlsplit(url).path
    except ValueError:
        return False
    decoded = urllib.parse.unquote(path)
    if "%2f" in path.lower() or "%5c" in path.lower() or "\\" in path or ";" in decoded or {".", ".."} & set(decoded.split("/")):
        return False
    for s in servers:
        base = str(s.get("url") or "")
        if base and (url == base or ("?" not in base and url.startswith(base + "?")) or url.startswith(base.rstrip("/") + "/")):
            return True
    return False


def parse_messages(body: str) -> list:
    """JSON-RPC messages from a JSON body (object or batch) or an SSE stream."""
    text = body.strip()
    chunks = [text] if text.startswith(("{", "[")) else ["\n".join(l[5:].lstrip() for l in block.splitlines() if l.startswith("data:")) for block in re.split(r"\r?\n\r?\n", text)]
    found = []
    for chunk in filter(None, chunks):
        try:
            data = json.loads(chunk)
        except ValueError:
            continue
        found += [m for m in (data if isinstance(data, list) else [data]) if isinstance(m, dict)]
    return found


class _EnvHttp:
    """Streamable-HTTP transport over RemoteEnv.http (taskbridge)."""

    def __init__(self, env: RemoteEnv, url: str, servers: list, timeout=300):
        if not mcp_allows(url, servers):
            raise McpError(f"{url} is not one of the task's MCP servers (nor a path under one)")
        self.env, self.url, self.servers, self.timeout = env, url, servers, timeout
        self.headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

    def post(self, message: dict, timeout: float | None = None) -> dict:
        body = json.dumps(message).encode()
        if len(body) > MAX_HTTP_BYTES:
            raise McpError("request body over the 10 MB http limit")
        try:
            r = self.env.http("POST", self.url, dict(self.headers), body, timeout or self.timeout)
        except RemoteError as e:
            raise McpError(f"http refused or failed: {e}")
        for k, v in r["headers"].items():
            if k.lower() == "mcp-session-id":
                self.headers["Mcp-Session-Id"] = v
        return r

    def delete_session(self):
        if "Mcp-Session-Id" in self.headers:
            try:
                self.env.http("DELETE", self.url, {k: v for k, v in self.headers.items() if k != "Content-Type"}, b"", 20)
            except Exception:
                pass

    def close(self):
        self.delete_session()


class _Stdio:
    """Local-development transport (explicit opt-in)."""

    def __init__(self, command, env=None):
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1, env={**os.environ, **(env or {})})
        self.q: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            try:
                self.q.put(json.loads(line))
            except ValueError:
                pass
        self.q.put(None)

    def request(self, message, timeout):
        self.proc.stdin.write(json.dumps(message) + "\n"); self.proc.stdin.flush()
        if "id" not in message:
            return None
        while True:
            try:
                m = self.q.get(timeout=timeout)
            except queue.Empty:
                raise McpError("MCP stdio request timed out")
            if m is None:
                raise McpError("MCP server exited")
            if m.get("id") == message["id"]:
                return m

    def close(self):
        try:
            self.proc.terminate(); self.proc.wait(timeout=3)
        except Exception:
            self.proc.kill()


class McpClient:
    def __init__(self, name: str, transport, guard=None, request_timeout=300.0, max_chars=20000, save_dir: Path | None = None):
        self.name, self.t, self.guard, self.timeout, self.max_chars, self.save_dir = name, transport, guard, request_timeout, max_chars, save_dir
        self._id, self.server_info, self.tools, self._saved = 0, {}, [], 0

    def _rpc(self, method, params=None, notify=False):
        to = self.timeout
        if self.guard:
            self.guard.check()
            to = self.guard.deadline.timeout_for(self.timeout)          # never wait past the working time
        msg = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        if not notify:
            self._id += 1; msg["id"] = self._id
        if isinstance(self.t, _Stdio):
            reply = self.t.request(msg, to)
            if notify:
                return None
            answer = reply
        else:
            r = self.t.post(msg, to)
            if r.get("truncated"):
                raise McpError(f"{method}: the answer is larger than the protocol carries")
            if notify:
                return None
            body = r["body"].decode("utf-8", "replace")
            if r["status"] >= 300:
                raise McpError(f"{method}: HTTP {r['status']}: {body[:300]!r}")
            answer = next((a for a in parse_messages(body) if a.get("id") == msg["id"]), None)
            if answer is None:
                raise McpError(f"{method}: no matching answer in {body[:300]!r}")
        if "error" in answer:
            raise McpError(f"{method}: {answer['error']}")
        res = answer.get("result")
        return res if isinstance(res, dict) else {}

    def initialize(self):
        r = self._rpc("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "engineering-agent", "version": "1.0"}})
        self.server_info = r.get("serverInfo", {})
        v = r.get("protocolVersion")
        if isinstance(self.t, _EnvHttp):
            self.t.headers["MCP-Protocol-Version"] = v if isinstance(v, str) and v else PROTOCOL_VERSION      # sent on every later request
        self._rpc("notifications/initialized", notify=True)
        return r

    def list_tools(self, max_pages=100):
        tools, cursor = [], None
        for _ in range(max_pages):
            page = self._rpc("tools/list", {"cursor": cursor} if cursor else {})
            for t in page.get("tools") if isinstance(page.get("tools"), list) else []:
                if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"]:
                    tools.append({**t, "description": str(t.get("description") or ""), "inputSchema": t["inputSchema"] if isinstance(t.get("inputSchema"), dict) else {}})
            cursor = page.get("nextCursor")
            if not cursor:
                break
        self.tools = tools
        return tools

    def call_tool(self, name, arguments=None) -> dict:
        try:
            r = self._rpc("tools/call", {"name": name, "arguments": arguments or {}})
        except McpError as e:
            return {"is_error": True, "text": f"MCP call failed: {e}"}
        except Exception as e:
            if type(e).__name__ in ("CancelledError", "DeadlineExceeded"):
                raise
            return {"is_error": True, "text": f"MCP call failed: {type(e).__name__}: {e}"}
        parts = []
        for c in r.get("content", []) if isinstance(r.get("content"), list) else []:
            if c.get("type") == "text":
                parts.append(str(c.get("text", "")))
            elif c.get("type") == "resource":
                res = c.get("resource", {}) or {}
                parts.append(res.get("text") or f"[resource {res.get('uri', '')}]")
            else:
                parts.append(f"[{c.get('type', 'content')} omitted]")
        text = "\n".join(parts) or json.dumps(r.get("structuredContent", {}))
        out = {"is_error": bool(r.get("isError")), "text": text}
        if len(text) > self.max_chars:
            self._saved += 1
            path = None
            if self.save_dir:
                self.save_dir.mkdir(parents=True, exist_ok=True)
                path = self.save_dir / f"{_safe(self.name)}_{_safe(name)}_{self._saved}.txt"
                path.write_text(text, encoding="utf-8")
            out.update(text=text[:self.max_chars], truncated=True, total_chars=len(text), saved_path=str(path) if path else None,
                       note="output truncated; read the saved file with read_file(page_from=...) for the rest" if path else "output truncated")
        return out

    def close(self):
        try:
            self.t.close()
        except Exception:
            pass


def _safe(s) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(s))


def connect(cfg: dict, env: RemoteEnv | None = None, guard=None, save_dir=None, servers: list | None = None, allow_stdio=False) -> McpClient:
    """Create + initialise a client for ONE server entry of the task frame. Raises McpError on failure (callers treat MCP as optional)."""
    name = _safe(cfg.get("name") or "server")[:24]
    if cfg.get("command"):
        if not allow_stdio:
            raise McpError("stdio MCP servers are not allowed in the evaluation environment (task servers are HTTP only)")
        cmd = cfg["command"] if isinstance(cfg["command"], list) else [cfg["command"], *cfg.get("args", [])]
        try:
            tr = _Stdio(cmd, cfg.get("env"))
        except OSError as e:
            raise McpError(f"cannot start MCP server {name}: {e}")
    elif cfg.get("url"):
        if env is None:
            raise McpError("an MCP URL can only be reached through the task environment (taskbridge http)")
        tr = _EnvHttp(env, str(cfg["url"]), servers if servers is not None else [cfg])
    else:
        raise McpError("server config needs 'url'")
    c = McpClient(name, tr, guard, save_dir=save_dir)
    try:
        c.initialize(); c.list_tools()
    except Exception:
        c.close(); raise
    return c


def attach_mcp_tools(tools: dict, client: McpClient, max_inline_chars: int = 60_000) -> list:
    """Register the server's tools in the agent registry (existing tools are never replaced). Exact names/schemas when the catalogue is small;
    search+call meta tools when it would flood the context."""
    names = []
    total = sum(len(json.dumps(t)) for t in client.tools)
    if total <= max_inline_chars:
        for t in client.tools:
            tname = re.sub(r"[^A-Za-z0-9_-]", "_", f"mcp__{client.name}__{t['name']}")[:64]
            if tname in tools:
                continue
            schema = t.get("inputSchema") or {}
            if schema.get("type") != "object":
                schema = {"type": "object", "properties": schema.get("properties", {}), **({"required": schema["required"]} if schema.get("required") else {})}
            remote = t["name"]
            tools[tname] = Tool(tname, f"[MCP:{client.name}] {t.get('description', '')}"[:900], schema, lambda _r=remote, **kw: client.call_tool(_r, kw))
            names.append(tname)
        return names

    def search(query="", limit=10):
        q = str(query).lower()
        hits = [t for t in client.tools if q in t["name"].lower() or q in t.get("description", "").lower()][: int(limit)]
        return {"total_tools": len(client.tools), "matches": [{"name": t["name"], "description": t["description"][:300], "inputSchema": t["inputSchema"]} for t in hits]}

    def call(tool, arguments=None):
        if not any(t["name"] == tool for t in client.tools):
            return {"is_error": True, "text": f"unknown MCP tool {tool!r}; use the search tool to find exact names"}
        return client.call_tool(tool, arguments or {})

    s_name, c_name = f"mcp__{client.name}__search", f"mcp__{client.name}__call"
    tools[s_name] = Tool(s_name, f"[MCP:{client.name}] The server has {len(client.tools)} tools (too many to list). Search them by name/description; returns exact names and input schemas.",
                         {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "number"}}}, search)
    tools[c_name] = Tool(c_name, f"[MCP:{client.name}] Call one tool by its exact name with its arguments (find names with {s_name}).",
                         {"type": "object", "properties": {"tool": {"type": "string"}, "arguments": {"type": "object"}}, "required": ["tool"]}, call)
    return [s_name, c_name]
