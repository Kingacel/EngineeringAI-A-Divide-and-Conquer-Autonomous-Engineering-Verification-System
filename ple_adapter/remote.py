"""Remote task environment interface used by the runner (the harness never touches task files directly).

HOW IT WORKS
    `RemoteEnv` is the small synchronous interface (exec / read_file / write_file / list_files / http) the runner and tools use.
    Two implementations exist:
      * `bridge.TaskbridgeRemoteEnv` - the PLE one: every call is forwarded to the official `taskbridge.Session` (see bridge.py);
      * `LocalDirEnv` - a local directory standing in for the task container (offline development and unit tests only).
    Nothing in this module speaks a wire protocol - the transport is the official taskbridge.
"""
from __future__ import annotations

import hashlib
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


class RemoteError(Exception):
    pass


@dataclass
class ExecResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    truncated: bool = False


@dataclass
class FileInfo:
    path: str
    size: int
    mtime: float = 0.0



class RemoteEnv(ABC):
    @abstractmethod
    def exec(self, cmd: str, cwd: str | None = None, timeout: float | None = None) -> ExecResult: ...
    @abstractmethod
    def read_file(self, path: str, max_bytes: int | None = None) -> bytes: ...
    @abstractmethod
    def write_file(self, path: str, data: bytes) -> None: ...
    @abstractmethod
    def list_files(self, path: str) -> list: ...
    def http(self, method: str, url: str, headers=None, body: bytes | None = None, timeout=60.0) -> dict:
        raise RemoteError("http not supported by this environment")

    def time_left(self):
        return None


class LocalDirEnv(RemoteEnv):
    """A local directory standing in for the task container (offline development, scripts/compare_models.py, unit tests).

    Paths are REAL absolute paths and must lie under `root` (anything else is refused), so shell commands, `test -e` and
    file operations all see the same files - exactly the behaviour of the evaluator's container, whose workdir is a plain directory.
    `http` (used by the MCP client) is allowed only to the URLs of `mcp_servers`, with the same rule the evaluator applies."""

    def __init__(self, root, mcp_servers=None, max_file_bytes=10_000_000):
        self.root, self.max, self.mcp_servers = Path(root).resolve(), max_file_bytes, list(mcp_servers or [])
        self.calls: list = []

    def _p(self, path) -> Path:
        p = Path(str(path))
        if not p.is_absolute():
            raise RemoteError(f"absolute path required: {path}")
        r = p.resolve()
        if self.root != r and self.root not in r.parents:
            raise RemoteError(f"path outside the task root: {path}")
        return r

    def exec(self, cmd, cwd=None, timeout=None):
        self.calls.append(("exec", cmd))
        try:
            r = subprocess.run(["bash", "-c", cmd], cwd=str(self._p(cwd)) if cwd else str(self.root), capture_output=True, timeout=timeout or 60)
        except subprocess.TimeoutExpired as e:
            return ExecResult(124, ((e.stdout or b"") + (e.stderr or b"")).decode("utf-8", "replace"), "", True)
        return ExecResult(r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace"))

    def read_file(self, path, max_bytes=None):
        self.calls.append(("read_file", str(path)))
        p = self._p(path)
        if not p.is_file():
            raise RemoteError(f"no such file: {path}")
        if p.stat().st_size > (max_bytes or self.max):
            raise RemoteError(f"file too large: {path}")
        return p.read_bytes()

    def write_file(self, path, data):
        self.calls.append(("write_file", str(path)))
        p = self._p(path); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)

    def list_files(self, path):
        base = self._p(path)
        if base.is_file():
            return [FileInfo(str(base), base.stat().st_size, base.stat().st_mtime)]
        if not base.is_dir():
            return []
        return [FileInfo(str(f), f.stat().st_size, f.stat().st_mtime) for f in sorted(base.rglob("*")) if f.is_file()]

    def http(self, method, url, headers=None, body=None, timeout=60.0):
        import urllib.error
        import urllib.request
        from .mcp import mcp_allows
        if not mcp_allows(url, self.mcp_servers):
            raise RemoteError("http: only the task's MCP servers can be reached")
        req = urllib.request.Request(url, body or None, headers or {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status, hdrs, data = resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            status, hdrs, data = e.code, dict(e.headers), e.read()
        return {"status": status, "headers": hdrs, "body": data[:10_000_000], "truncated": len(data) > 10_000_000}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
