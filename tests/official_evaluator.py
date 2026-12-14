"""An offline emulation of the PLE evaluator for tests, driven by the OFFICIAL frame validators (tests/official_kit/protocol.py).

HOW IT WORKS: it connects to the harness (`serve.py`) like the evaluator, sends the official `task` frame (protocol.task_message), then answers
exec / read_file / write_file / http requests against a local directory that plays the task container (its workdir is a real temp path, so no
path remapping is needed). EVERY frame the harness sends is validated with the official `parse_frame`, `check_request`, `check_usage`; any
failure, a second final frame, more than MAX_IN_FLIGHT requests at once, or a missing `done` after `cancel` within CANCEL_GRACE_SEC is recorded
in `violations`. HTTP goes only to the task's MCP servers (official `mcp_allows`). It is NOT the real evaluator - Docker/egress behaviour is not
emulated - but it exercises the real protocol rules the kit publishes.
"""
import asyncio
import base64
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
import importlib.util
HAVE_REAL_WEBSOCKETS = importlib.util.find_spec("websockets") is not None      # decided BEFORE the shim directory is on the path
sys.path.append(str(HERE / "shims"))      # APPENDED: provides `_wscodec` always, and a `websockets` stand-in ONLY when the real package is not installed
sys.path.insert(0, str(HERE))

import _wscodec
from official_kit import protocol


class Evaluator:
    def __init__(self, port, workdir, instruction, mcp_servers=None, agent_timeout_sec=120, cancel_after=None, max_wait=180, hold_requests=False, limits=None):
        self.port, self.workdir, self.instruction = port, Path(workdir), instruction
        self.mcp_servers, self.agent_timeout_sec, self.cancel_after, self.max_wait = mcp_servers or [], agent_timeout_sec, cancel_after, max_wait
        self.frames, self.requests, self.logs, self.usages, self.violations = [], [], [], [], []
        self.final, self.cancelled_at, self.final_at, self.in_flight, self.max_in_flight = None, None, None, 0, 0
        self.finals = 0
        self.limits_override = limits or {}

    async def run(self):
        ws = await _wscodec.client_connect("127.0.0.1", self.port)
        task = protocol.task_message(session="test-session", instruction=self.instruction, workdir=str(self.workdir), agent_timeout_sec=self.agent_timeout_sec,
                                     mcp_servers=self.mcp_servers)
        task["limits"].update(self.limits_override)                  # lets a test declare e.g. a smaller exec_timeout_sec
        await ws.send(json.dumps(task))
        t0 = time.monotonic(); pending = set()
        try:
            while time.monotonic() - t0 < self.max_wait:
                if self.cancel_after is not None and self.cancelled_at is None and time.monotonic() - t0 >= self.cancel_after:
                    self.cancelled_at = time.monotonic(); await ws.send(json.dumps({"type": "cancel"}))
                if self.cancelled_at and time.monotonic() - self.cancelled_at > protocol.CANCEL_GRACE_SEC + 1 and self.final is None:
                    self.violations.append(f"no done within {protocol.CANCEL_GRACE_SEC} s of the cancel"); break
                try:
                    raw = await asyncio.wait_for(ws.recv(), 0.25)
                except asyncio.TimeoutError:
                    continue
                except _wscodec.ConnectionClosed:
                    break
                if self.final is not None:
                    self.violations.append("frame after the final message"); continue
                try:
                    msg = protocol.parse_frame(raw)
                except protocol.ProtocolError as e:
                    self.violations.append(f"parse_frame: {e}"); continue
                self.frames.append(msg)
                kind = msg["type"]
                if kind in protocol.REQUESTS:
                    pending.add(asyncio.create_task(self._handle(ws, msg)))
                elif kind == "log":
                    self.logs.append(str(msg.get("text", "")))
                elif kind == "usage":
                    try:
                        self.usages.append(protocol.check_usage(msg))
                    except protocol.ProtocolError as e:
                        self.violations.append(f"usage: {e}")
                else:
                    self.finals += 1; self.final, self.final_at = msg, time.monotonic()
                    if self.finals > 1:
                        self.violations.append("more than one final frame")
                    break
        finally:
            for t in pending:
                t.cancel()
            await ws.close()
        return self

    @property
    def done_after_cancel(self):
        return bool(self.cancelled_at and self.final and self.final["type"] == "done" and self.final_at - self.cancelled_at <= protocol.CANCEL_GRACE_SEC)

    async def _handle(self, ws, msg):
        self.in_flight += 1; self.max_in_flight = max(self.max_in_flight, self.in_flight)
        if self.in_flight > protocol.MAX_IN_FLIGHT:
            self.violations.append(f"more than {protocol.MAX_IN_FLIGHT} requests in flight")
        try:
            try:
                req = protocol.check_request(msg)
            except protocol.ProtocolError as e:
                self.violations.append(f"request {msg.get('type')}: {e}")
                rid = protocol.answerable_id(msg.get("id"))
                if rid:
                    await ws.send(json.dumps(protocol.error_result(rid, str(e))))
                return
            self.requests.append(req)
            if self.cancelled_at:
                await ws.send(json.dumps({"type": "result", "id": req["id"], "ok": False, "error": "cancelled: the time is up"})); return
            out = await asyncio.to_thread(self._execute, req)
            await ws.send(json.dumps({"type": "result", "id": req["id"], **out}))
        finally:
            self.in_flight -= 1

    # ---- the "task container" -----------------------------------------------------------------
    def _execute(self, r):
        k = r["type"]
        try:
            if k == "exec":
                try:
                    p = subprocess.run(["bash", "-c", r["command"]], cwd=self.workdir, capture_output=True, timeout=r["timeout_sec"])
                    out, code, to = p.stdout + p.stderr, p.returncode, False
                except subprocess.TimeoutExpired as e:
                    out, code, to = (e.stdout or b"") + (e.stderr or b""), 124, True
                trunc = len(out) > protocol.MAX_OUTPUT_BYTES
                if trunc:
                    h = protocol.MAX_OUTPUT_BYTES // 2; out = out[:h] + b"\n[... truncated ...]\n" + out[-h:]
                return {"exit_code": code, "output": out.decode("utf-8", "replace"), "truncated": trunc, "timed_out": to}
            if k == "read_file":
                p = self._path(r["path"])
                if not p.is_file():
                    return {"ok": False, "error": f"{r['path']}: not a regular file or does not exist"}
                data = p.read_bytes(); cut = len(data) > 10_000_000
                return {"ok": True, "content_b64": base64.b64encode(data[:10_000_000]).decode(), "size": len(data), "truncated": cut}
            if k == "write_file":
                p = self._path(r["path"]); p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "ab" if r["append"] else "wb") as f:
                    f.write(r["content"])
                return {"ok": True, "size": p.stat().st_size}
            if k == "http":
                if not protocol.mcp_allows(r["url"], self.mcp_servers):
                    return {"ok": False, "error": "http: only the task's MCP servers can be reached"}
                req = urllib.request.Request(r["url"], r["body"] or None, r["headers"], method=r["method"])
                try:
                    with urllib.request.urlopen(req, timeout=r["timeout_sec"]) as resp:
                        status, headers, body = resp.status, dict(resp.headers), resp.read()
                except urllib.error.HTTPError as e:
                    status, headers, body = e.code, dict(e.headers), e.read()
                return {"ok": True, "status": status, "headers": headers, "body_b64": base64.b64encode(body[:10_000_000]).decode(), "truncated": len(body) > 10_000_000}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
        return {"ok": False, "error": "unknown request"}

    def _path(self, p):
        q = Path(p)
        return q if q.is_absolute() else self.workdir / q


def start_mcp_stub(port):
    """Start the official kit's MCP stub on 127.0.0.1:port; returns (process, secret_word)."""
    from official_mcp_stub import STUB
    proc = subprocess.Popen([sys.executable, "-I", "-c", STUB, str(port)], stdout=subprocess.PIPE, text=True)
    return proc, proc.stdout.readline().strip()


def spawn_harness(port, env_extra, cwd):
    pythonpath = str(cwd) if HAVE_REAL_WEBSOCKETS else f"{HERE / 'shims'}:{cwd}"      # the shim must never shadow a real `websockets`
    env = {**os.environ, "PORT": str(port), "PYTHONPATH": pythonpath, "PYTHONUNBUFFERED": "1", **env_extra}
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        env.pop(k, None)
    proc = subprocess.Popen([sys.executable, str(Path(cwd) / "serve.py")], cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return proc


def wait_listening(port, timeout=30):
    import socket
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close(); return True
        except OSError:
            time.sleep(0.1)
    return False
