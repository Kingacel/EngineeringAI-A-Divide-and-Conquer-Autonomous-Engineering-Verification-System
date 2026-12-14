"""Local development-set comparison runner (NOT the official evaluation).

HOW IT WORKS: for every task folder (<tasks>/<name>/task.md + inputs; optional outputs.json listing deliverable paths) and every
model label, it runs ple_adapter.TaskRunner on a LocalDirEnv copy of the task and records STRUCTURAL results only - deliverables
delivered/valid, timeouts, errors, wall time, model calls, tokens. It does not score engineering correctness: that needs the
official PLE verifiers/judge (`uv run python eval/run.py`), which were unavailable offline. Models are selected through the
standard environment variables per label, e.g.:
    python scripts/compare_models.py TASKS_DIR --model labelA=MODEL_NAME=m1,MODEL_BASE_URL=https://host/v1 --model labelB=MODEL_NAME=m2,MODEL_BASE_URL=...
MODEL_API_KEY is read from the environment, never from arguments or files. Output: JSON summary (also printed as a table).
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ple_adapter.deadline import Deadline, Guard
from ple_adapter.remote import LocalDirEnv
from ple_adapter.task_context import TaskContext
from ple_adapter.runner import TaskRunner

PROVIDER_VARS = ("MODEL_NAME", "MODEL_BASE_URL", "MODEL_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_KEY")


def run_one(task_dir: Path, env_overrides: dict, deadline_s=1800, llm_factory=None):
    work = Path(tempfile.mkdtemp(prefix="cmp_"))
    shutil.copytree(task_dir, work / "remote" / "task")
    outputs = json.loads((task_dir / "outputs.json").read_text()) if (task_dir / "outputs.json").exists() else []
    prompt = (task_dir / "task.md").read_text() if (task_dir / "task.md").exists() else "Analyse the inputs."
    saved = {k: os.environ.get(k) for k in PROVIDER_VARS}
    for k in PROVIDER_VARS:
        os.environ.pop(k, None)
    os.environ.update(env_overrides)
    try:
        root = work / "remote"
        listing = ("\nWrite deliverables to: " + ", ".join(str(root / "out" / o) for o in outputs)) if outputs else ""
        ctx = TaskContext(prompt + listing, str(root / "task"), time_left=lambda: float(deadline_s))
        t = time.monotonic()
        res = TaskRunner(llm_factory=llm_factory, workspace_base=work).run(ctx, LocalDirEnv(root), Guard(Deadline(deadline_s)))
        return {"task": task_dir.name, "status": res.status, "seconds": round(time.monotonic() - t, 2), "deliverables": len(res.manifest.entries),
                "valid": sum(1 for e in res.manifest.entries if e.validation_status == "VALID"), "usage": res.usage, "errors": res.errors[:3]}
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
        shutil.rmtree(work, ignore_errors=True)


def compare(tasks_dir: Path, models: dict, **kw):
    rows = {}
    for label, env in models.items():
        results = [run_one(d, env, **kw) for d in sorted(p for p in Path(tasks_dir).iterdir() if p.is_dir())]
        n = len(results) or 1
        rows[label] = {"tasks": len(results), "completed": sum(r["status"] == "done" for r in results), "partial": sum(r["status"] == "partial" for r in results),
                       "error": sum(r["status"] == "error" for r in results), "zero_valid_deliverables": sum(r["valid"] == 0 for r in results),
                       "avg_seconds": round(sum(r["seconds"] for r in results) / n, 2), "model_calls": sum(r["usage"].get("calls", 0) for r in results),
                       "prompt_tokens": sum(r["usage"].get("prompt_tokens", 0) for r in results), "completion_tokens": sum(r["usage"].get("completion_tokens", 0) for r in results),
                       "note": "structural results only - not an engineering score", "per_task": results}
    return rows


def main(argv):
    if len(argv) < 2:
        print(__doc__); return 2
    models = {}
    i = 2
    while i < len(argv):
        if argv[i] == "--model":
            label, _, rest = argv[i + 1].partition("=")
            models[label] = dict(kv.split("=", 1) for kv in rest.split(",") if "=" in kv); i += 2
        else:
            i += 1
    out = compare(Path(argv[1]), models or {"offline": {}})
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
