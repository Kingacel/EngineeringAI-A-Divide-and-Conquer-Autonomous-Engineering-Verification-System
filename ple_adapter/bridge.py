"""Async/sync boundary: the official (asyncio) taskbridge Session <-> the synchronous TaskRunner (plan section 5.1).

HOW IT WORKS
    taskbridge runs the harness handler on ONE asyncio event loop. The engineering agent and `TaskRunner` are synchronous, so the
    handler runs the runner in a worker thread (`asyncio.to_thread`) and every runner -> container call goes through `LoopBridge.call`,
    which submits exactly one coroutine to the taskbridge loop with `run_coroutine_threadsafe` and blocks the WORKER thread (never the
    loop) until it finishes. Because the loop stays free, requests are serviced, the evaluator's `cancel` is noticed and pings/frames keep
    flowing. Exceptions are mapped: taskbridge.Cancelled -> deadline.CancelledError, taskbridge.TaskError -> remote.RemoteError.
    `TaskbridgeRemoteEnv` implements the RemoteEnv interface on top of it (exec / read_file / write_file / list_files / http).
    All paths are resolved against the task `workdir` with TaskContext.resolve; no local `open()` is ever used for task files.
    `watch_cancel` mirrors the session's asyncio cancel Event onto the thread-safe CancelToken used by the deadline guard.
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hashlib
import re

import taskbridge

from .deadline import CancelledError, CancelToken
from .remote import ExecResult, FileInfo, RemoteEnv, RemoteError
from .task_context import TaskContext

READ_LIMIT = 10_000_000          # protocol: one read returns at most 10 MB
FIND_LIMIT = 5000                # lines of a directory listing
PART_BYTES = 60_000              # raw bytes per exec slice: its base64 (80 KB) fits the 100 KB output limit
PART_WORKERS = 6                 # protocol allows 8 requests in flight
MAX_PARTS_BYTES = 256 * 1024 * 1024


class LoopBridge:
    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop

    def call(self, coro, timeout: float | None = None):
        """Run `coro` on the taskbridge loop from a worker thread and return its result."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:                       # would deadlock: the loop cannot wait for itself
            coro.close()
            raise RuntimeError("LoopBridge.call used on the event-loop thread; run synchronous work in a worker thread")
        if self.loop.is_closed():
            coro.close()
            raise RemoteError("the taskbridge event loop is closed")
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return fut.result(timeout)
        except taskbridge.Cancelled:
            raise CancelledError("task cancelled by the evaluator") from None
        except taskbridge.TaskError as exc:
            raise RemoteError(str(exc)) from None
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise RemoteError(f"no answer within {timeout} s") from None
        except concurrent.futures.CancelledError:
            raise CancelledError("operation cancelled") from None

    def fire(self, coro):
        """Schedule a one-way coroutine (log / usage) without waiting; failures are swallowed (they never affect the task)."""
        if self.loop.is_closed():
            coro.close()
            return
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)


async def watch_cancel(session, token: CancelToken):
    """Propagate the evaluator's cancel / connection loss to the thread-safe token."""
    await session.cancelled.wait()
    token.cancel("evaluator cancelled the task or closed the connection")


class TaskbridgeRemoteEnv(RemoteEnv):
    def __init__(self, session, bridge: LoopBridge, ctx: TaskContext | None = None):
        self.session, self.bridge = session, bridge
        self.ctx = ctx or TaskContext.from_session(session)

    def time_left(self):
        return self.session.time_left()

    def exec(self, cmd, cwd=None, timeout=None):
        command = f"cd {_q(self.ctx.resolve(cwd))} && {{ {cmd}\n}}" if cwd else cmd
        r = self.bridge.call(self.session.exec(command, int(timeout) if timeout else 120))
        return ExecResult(int(r.get("exit_code", 0)), str(r.get("output", "")), "", bool(r.get("timed_out")), bool(r.get("truncated")))

    def read_file(self, path, max_bytes=None):
        p = self.ctx.resolve(path)
        r = self.bridge.call(self.session.read_result(p))
        if not r.get("ok"):
            raise RemoteError(str(r.get("error") or f"cannot read {p}"))
        size = int(r.get("size") or 0)
        if max_bytes is not None and size > max_bytes:
            raise RemoteError(f"{p} is {size} bytes, over the {max_bytes} allowed here")
        if r.get("truncated"):                                       # protocol: one read returns at most 10 MB -> "read it in parts"
            return self._read_in_parts(p, size)
        return base64.b64decode(r["content_b64"])

    def _read_in_parts(self, p: str, size: int) -> bytes:
        """Large file: parallel `dd | base64` slices through exec (each reply stays under the 100 KB output limit), then a SHA-256 check."""
        if size > MAX_PARTS_BYTES:
            raise RemoteError(f"{p} is {size} bytes, over the {MAX_PARTS_BYTES} this harness will transfer")
        n = -(-size // PART_BYTES)
        def part(i):
            r = self.exec(f"dd if={_q(p)} bs={PART_BYTES} skip={i} count=1 2>/dev/null | base64 -w0", None, 60)
            if r.exit_code != 0 or r.truncated:
                raise RemoteError(f"reading part {i + 1}/{n} of {p} failed")
            return base64.b64decode(r.stdout.strip())
        with concurrent.futures.ThreadPoolExecutor(max_workers=PART_WORKERS) as ex:
            data = b"".join(ex.map(part, range(n)))
        if len(data) != size:
            raise RemoteError(f"{p}: got {len(data)} of {size} bytes")
        want = self.exec(f"sha256sum {_q(p)}", None, 120).stdout.split()
        if want and want[0] != hashlib.sha256(data).hexdigest():
            raise RemoteError(f"{p}: checksum mismatch after reading in parts")
        return data

    def write_file(self, path, data):
        self.bridge.call(self.session.write_file(self.ctx.resolve(path), data))   # taskbridge chunks to 4 MiB parts

    def list_files(self, path):
        p = self.ctx.resolve(path)
        r = self.exec(f"find {_q(p)} -type f -printf '%p\\t%s\\t%T@\\n' 2>/dev/null | head -n {FIND_LIMIT}")
        out = []
        for line in r.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 3:
                try:
                    out.append(FileInfo(parts[0], int(parts[1]), float(parts[2])))
                except ValueError:
                    continue
        return out

    def http(self, method, url, headers=None, body=None, timeout=60.0):
        r = self.bridge.call(self.session.http(url, method, headers or {}, body or b"", int(timeout)))
        return {"status": r["status"], "headers": r["headers"], "body": r["body"], "truncated": r["truncated"]}


def _q(s: str) -> str:
    return "'" + str(s).replace("'", "'\\''") + "'"


_SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{20,}|Bearer\s+[A-Za-z0-9._-]{20,})")


def redact(text: str, secrets=()) -> str:
    """Remove credentials from anything sent to the evaluator's log."""
    for s in secrets:
        if s and len(s) >= 8:
            text = text.replace(s, "[redacted]")
    return _SECRET.sub("[redacted]", text)
