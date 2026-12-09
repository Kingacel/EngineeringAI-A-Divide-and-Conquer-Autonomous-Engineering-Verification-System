"""Local scratch workspace for the engineering tools (the task's own files stay in the task container).

HOW IT WORKS
    `Workspace` creates a private temp directory under TMPDIR/HOME (the only writable areas of the serve container) with `inputs/` (CAD files
    fetched for the deterministic pre-analysis) and `outputs/` (the core tools' scratch area, fetched files, MCP saved outputs). `safe_rel`
    turns a container path into a safe relative path (no `..`), so mirrored files can never escape the workspace. Nothing here talks to the
    evaluator; transfer happens only through task_tools / runner via the environment.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path, PurePosixPath


from .task_context import PathError  # one PathError type for both modules


def safe_rel(remote_path: str) -> PurePosixPath:
    parts = [p for p in PurePosixPath(str(remote_path).replace("\\", "/")).parts if p not in ("/", "", ".")]
    if ".." in parts:
        raise PathError(f"path traversal rejected: {remote_path}")
    if not parts:
        raise PathError("empty path")
    return PurePosixPath(*parts)


class Workspace:
    def __init__(self, base=None, keep=False):
        base = base or os.environ.get("TMPDIR") or os.environ.get("HOME") or tempfile.gettempdir()
        self.root = Path(tempfile.mkdtemp(prefix="ple_ws_", dir=base))
        self.inputs, self.outputs = self.root / "inputs", self.root / "outputs"
        self.inputs.mkdir(); self.outputs.mkdir()
        self.keep = keep

    def local_for_input(self, remote_path) -> Path:
        return self.inputs / safe_rel(remote_path)

    def local_for_output(self, remote_path) -> Path:
        p = self.outputs / safe_rel(remote_path); p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def cleanup(self):
        if not self.keep:
            shutil.rmtree(self.root, ignore_errors=True)
