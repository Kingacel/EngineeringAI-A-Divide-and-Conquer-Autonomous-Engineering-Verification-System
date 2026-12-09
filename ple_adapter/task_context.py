"""TaskContext - the official task frame (docs/protocol.md section 1) in a form the runner can use without asyncio.

HOW IT WORKS
    `TaskContext.from_session(session)` copies what `taskbridge.Session` exposes: the verbatim instruction, `workdir`, the nested
    `limits` (agent_timeout_sec, exec_timeout_sec, max_output_bytes, max_write_bytes), the declared `mcp_servers`, the session id and the
    protocol version. `time_left` stays a callable bound to the session so the deadline always follows the evaluator's clock.
    `resolve()` turns a task path into an absolute POSIX container path against `workdir` (the evaluator resolves relative paths the same
    way); it refuses NUL bytes and empty paths and normalises `.`/`..` lexically so a deliverable can never be computed outside `/`.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from typing import Callable

DEFAULT_LIMITS = {"agent_timeout_sec": None, "exec_timeout_sec": 600, "max_output_bytes": 100_000, "max_write_bytes": 10_000_000}
UNTIMED_BUDGET_S = 6 * 3600.0          # kept for compatibility; the cap itself lives in execution.COMPETITION_TASK_LIMIT_S


class PathError(ValueError):
    pass


@dataclass
class TaskContext:
    instruction: str
    workdir: str = "/"
    limits: dict = field(default_factory=lambda: dict(DEFAULT_LIMITS))
    mcp_servers: list = field(default_factory=list)
    session_id: str = ""
    protocol: int | None = None
    time_left: Callable[[], float | None] = lambda: None

    @classmethod
    def from_session(cls, session) -> "TaskContext":
        task = getattr(session, "task", {}) or {}
        limits = {**DEFAULT_LIMITS, **{k: v for k, v in (session.limits or {}).items() if k in DEFAULT_LIMITS}}
        return cls(session.instruction, session.workdir or "/", limits, list(session.mcp_servers or []), str(task.get("session") or ""),
                   task.get("protocol"), session.time_left)

    def budget_s(self) -> float:
        """Seconds to plan with: the declared time left, never above the 6-hour competition limit; 6 h when the task declares none."""
        from .execution import capped_budget
        return capped_budget(self.time_left())

    def resolve(self, path: str) -> str:
        if not isinstance(path, str) or not path.strip():
            raise PathError("empty path")
        if "\x00" in path:
            raise PathError("path holds a NUL byte")
        p = path.strip().replace("\\", "/")
        full = p if p.startswith("/") else posixpath.join(self.workdir or "/", p)
        return posixpath.normpath(full)
