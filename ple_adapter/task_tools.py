"""Tools that act IN THE TASK CONTAINER (through taskbridge), added to the existing agent registry next to the untouched engineering tools.

HOW IT WORKS
    The engineering core's tools (analyse_model, size_cables, run_python, ...) keep working on a LOCAL scratch workspace. The task's files and
    deliverables live in the task container, so these tools bridge the two:
      task_bash        run a shell command in the container (starts in workdir; fresh subshell each call)
      task_list_files  list files under a container path
      task_read_file   read a container file (text; PDF/DOCX/XLSX are converted to text with the core file reader)
      task_write_file  create/overwrite/append a container file (text)
      task_fetch       copy a container file into the local scratch workspace so core tools can use it (returns the local path)
      task_push        copy a local scratch file to a container path (binary-safe) and verify it by reading it back
    The descriptions of the core's local file tools are prefixed "[local scratch]" so the model never mistakes them for the container.
    All paths resolve against the task workdir; results are clipped so one call cannot flood the context.
"""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from engineering_agent.agent import fileio
from engineering_agent.agent.tools import Tool

from .remote import RemoteEnv, RemoteError, sha256
from .task_context import PathError, TaskContext

CLIP = 20_000
LOCAL_FILE_TOOLS = ("list_files", "read_file", "write_file")


def clip(text: str, limit: int = CLIP) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n[... {len(text) - limit} characters cut ...]\n{text[-half:]}"


def add_task_tools(tools: dict, env: RemoteEnv, ctx: TaskContext, scratch: Path, log=lambda t: None, time_cap=None) -> list:
    """`time_cap()` -> seconds of working time left; when given, command timeouts are clamped to it and nothing starts when it is ~0."""
    scratch = Path(scratch); (scratch / "fetched").mkdir(parents=True, exist_ok=True)
    n, st = {"type": "number"}, {"type": "string"}

    def guarded(fn):
        def run(**kw):
            try:
                return fn(**kw)
            except (RemoteError, PathError) as e:                  # ordinary failures go back to the model as text
                return {"error": f"{type(e).__name__}: {e}"}
        return run

    def clamp(requested):
        wanted = min(max(int(requested), 1), int(ctx.limits.get("exec_timeout_sec") or 600))      # the task's own exec limit
        if time_cap is None:
            return wanted
        left = time_cap()
        if left < 2:
            raise RemoteError("no working time left for a new command; finalize the deliverables")
        return max(1, int(min(wanted, left - 1)))

    def t_bash(command, timeout_sec=120):
        r = env.exec(str(command), None, clamp(timeout_sec))
        return clip(f"exit code {r.exit_code}{' (timed out)' if r.timed_out else ''}{' (output truncated)' if r.truncated else ''}\n{r.stdout}")

    def t_list(path=None):
        files = env.list_files(path or ctx.workdir)
        return {"count": len(files), "files": [{"path": f.path, "bytes": f.size} for f in files[:500]], "note": "first 500 shown" if len(files) > 500 else ""}

    def t_read(path, page_from=0):
        p = ctx.resolve(path)
        data = env.read_file(p)
        ext = Path(p).suffix.lower()
        if ext in (".pdf", ".docx", ".xlsx", ".xlsm"):
            tmp = scratch / "fetched" / ("read_" + hashlib.sha1(p.encode()).hexdigest()[:10] + ext)
            tmp.write_bytes(data)
            return fileio.read_any(tmp, page_from=int(page_from))
        text = data.decode("utf-8", "replace")
        chunk = text[int(page_from):int(page_from) + fileio.MAX_CHARS]
        more = f"\n...[{len(text) - int(page_from) - fileio.MAX_CHARS} more chars; call again with page_from={int(page_from) + fileio.MAX_CHARS}]" if len(text) > int(page_from) + fileio.MAX_CHARS else ""
        return chunk + more

    def t_write(path, content, append=False):
        p = ctx.resolve(path)
        if "\x00" in str(content):
            return {"error": "content holds a NUL byte; use task_push for binary files"}
        data = str(content).encode("utf-8")
        if append:
            _append(env, p, data)
        else:
            env.write_file(p, data)
        log(f"wrote a file ({len(data)} bytes)")
        return {"written": p, "bytes": len(data)}

    def t_fetch(path):
        p = ctx.resolve(path)
        data = env.read_file(p)
        local = scratch / "fetched" / p.lstrip("/")
        local.parent.mkdir(parents=True, exist_ok=True); local.write_bytes(data)
        return {"remote": p, "local_path": str(local), "bytes": len(data)}

    def t_push(local_path, remote_path):
        lp = Path(local_path).resolve()
        if scratch.resolve() not in lp.parents and lp != scratch.resolve():
            return {"error": "local_path must be inside the local scratch workspace"}
        if not lp.is_file():
            return {"error": f"no such local file: {local_path}"}
        data, p = lp.read_bytes(), ctx.resolve(remote_path)
        env.write_file(p, data)
        back = env.read_file(p, len(data) + 1)
        if sha256(back) != sha256(data):
            return {"error": f"read-back of {p} did not match what was written"}
        log(f"pushed a file ({len(data)} bytes)")
        return {"written": p, "bytes": len(data), "verified": True}

    reg = [
        Tool("task_bash", "Run a bash command IN THE TASK CONTAINER (starts in the task workdir; each call is a fresh shell). Returns exit code and output.",
             {"type": "object", "properties": {"command": st, "timeout_sec": n}, "required": ["command"]}, guarded(t_bash)),
        Tool("task_list_files", "List files under a path in the task container (default: workdir).", {"type": "object", "properties": {"path": st}}, guarded(t_list)),
        Tool("task_read_file", "Read a file from the task container (text; PDF/DOCX/XLSX are converted to text). Use page_from to continue.",
             {"type": "object", "properties": {"path": st, "page_from": n}, "required": ["path"]}, guarded(t_read)),
        Tool("task_write_file", "Create/overwrite (or append to) a TEXT file in the task container; parent folders are created. This is where deliverables must end up.",
             {"type": "object", "properties": {"path": st, "content": st, "append": {"type": "boolean"}}, "required": ["path", "content"]}, guarded(t_write)),
        Tool("task_fetch", "Copy a task-container file into the LOCAL scratch workspace so the engineering tools (import_model, run_python ...) can use it.",
             {"type": "object", "properties": {"path": st}, "required": ["path"]}, guarded(t_fetch)),
        Tool("task_push", "Copy a LOCAL scratch file (e.g. an xlsx/docx/pdf/ifc you generated) to a path in the task container, byte-exact, and verify it.",
             {"type": "object", "properties": {"local_path": st, "remote_path": st}, "required": ["local_path", "remote_path"]}, guarded(t_push)),
    ]
    for t in reg:
        tools[t.name] = t
    if time_cap is not None and "run_python" in tools and not getattr(tools["run_python"], "_clamped", False):
        core = tools["run_python"].fn                                   # same local tool, but its timeout can never outlive the working time
        def run_python(code, timeout=120):
            try:
                return core(code, clamp(timeout))
            except RemoteError as e:
                return {"error": str(e)}
        tools["run_python"].fn = run_python; tools["run_python"]._clamped = True
    for name in LOCAL_FILE_TOOLS:                                  # avoid confusing local scratch tools with the container
        if name in tools and not tools[name].description.startswith("[local scratch]"):
            tools[name].description = "[local scratch] " + tools[name].description
    return [t.name for t in reg]


def _append(env: RemoteEnv, path: str, data: bytes):
    try:
        old = env.read_file(path)
    except RemoteError:
        old = b""
    env.write_file(path, old + data)
