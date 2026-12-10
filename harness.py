"""PLE competition harness entry point (wraps the engineering_agent package).

HOW IT WORKS
    `run_task(task_dir, out_dir)` is protocol-independent: it discovers the task's input files,
    builds a task prompt from any instruction file (task.md / README / instructions*), reads
    text-like inputs for context, then hands everything to `EngineeringAgent`. The agent uses
    the model injected by the evaluator proxy (MODEL_BASE_URL / OPENAI_BASE_URL) and writes
    deliverables (reports, IFC, JSON) into `out_dir`. `serve.py` adapts this to the kit's
    WebSocket protocol. NOTE: the exact kit protocol and output conventions must be confirmed
    against google-research/ple's submission-template; this file does not assume them.
"""
from __future__ import annotations

import json
from pathlib import Path

from engineering_agent.agent.agent import EngineeringAgent
from engineering_agent.agent.tools import Session

TEXT_EXT = {".md", ".txt", ".csv", ".json", ".yaml", ".yml"}
INSTRUCTION_HINTS = ("task", "instruction", "readme", "prompt")


def discover(task_dir: Path):
    files = sorted(p for p in task_dir.rglob("*") if p.is_file())
    instr = next((p for p in files if p.suffix.lower() in TEXT_EXT and any(h in p.name.lower() for h in INSTRUCTION_HINTS)), None)
    return files, instr


def run_task(task_dir, out_dir, max_steps: int = 60, prompt_override: str = "") -> dict:
    task_dir, out_dir = Path(task_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files, instr = discover(task_dir) if task_dir.is_dir() else ([], None)
    prompt = prompt_override or (instr.read_text(errors="replace")[:20000] if instr else "Analyse the provided engineering inputs and produce the requested deliverables.")
    listing = "\n".join(f"- {p.relative_to(task_dir)} ({p.stat().st_size} bytes)" for p in files[:200])
    agent = EngineeringAgent(Session(out_dir=out_dir, input_dir=task_dir if task_dir.is_dir() else None), max_steps=max_steps)
    result = agent.run(f"{prompt}\n\nInput files:\n{listing}\nWrite all deliverables to {out_dir}.", [str(p) for p in files])
    (out_dir / "agent_trace.json").write_text(json.dumps(agent.trace, indent=1, default=str), encoding="utf-8")
    return result
