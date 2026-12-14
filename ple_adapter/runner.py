"""Task runner: official task -> existing engineering agent (+ container tools, MCP) -> deliverables verified IN the container -> truthful final message.

HOW IT WORKS (one task; everything synchronous, executed in a worker thread by handler.solve)
    1 inventory   list the task's files (workdir + absolute folders named in the instruction) through the environment - names/sizes only.
    2 plan        planner.plan_task on the VERBATIM instruction: discipline, deliverable paths (resolved against workdir), units, standards,
                  constraints, pipeline. A CAD pipeline is chosen only when a CAD file AND a geometry intent exist.
    3 pre-analysis (cad3d / ifc_generate only) fetch just the CAD files into a local scratch workspace and run the EXISTING import + analysis
                  tools deterministically - no model call.
    4 agent       engineering_agent's LLM loop with: the engineering tools (unchanged), task_* container tools, the task's MCP tools; stop hook
                  (deadline/cancel), acceptance check (all deliverables exist and validate -> finish), progress -> session log / final message.
    5 collect     per deliverable: exists in the container? else push the local twin, else synthesise ONLY from real analysis state, else MISSING.
    6 verify      download what is in the container, re-open it with an independent validator, fill the delivery manifest.
    7 final       a message built from the manifest (never claims a file that is not there). The caller sends it exactly once (taskbridge).
    Deadline: steps 5-7 may use the wrap-up reserve; nothing new is started once the agent stage is out of time or cancelled.
"""
from __future__ import annotations

import posixpath
import re
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from engineering_agent.agent.agent import EngineeringAgent
from engineering_agent.agent.tools import Session
from engineering_agent.analysis.report import build_report, result_to_dict

from . import deliverables as D
from .deadline import CancelledError, DeadlineExceeded, Guard
from .execution import ExecutionBudget, ExecutionMonitor, Progress, TimeCoach
from .mcp import McpError, attach_mcp_tools, connect
from .model_client import ModelConfigError, ModelError, ResilientLLM, configured
from .planner import TaskPlan, plan_task
from .remote import RemoteEnv, RemoteError
from .task_context import PathError, TaskContext
from .task_tools import add_task_tools
from .workspace import Workspace, safe_rel

ABS_DIR = re.compile(r"(?<![\w.])(/(?:[\w.-]+/)*[\w.-]+/?)")
READ_CAP = 10_000_000


@dataclass
class Hooks:
    log: object = lambda text: None
    usage: object = lambda model, i, o, c: None
    final: object = lambda text: None


@dataclass
class RunResult:
    status: str = "done"                      # done | partial | cancelled | error
    summary: str = ""
    final_message: str = ""
    manifest: D.DeliveryManifest = field(default_factory=D.DeliveryManifest)
    plan: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)
    timings: dict = field(default_factory=dict)
    inventory: dict = field(default_factory=dict)
    trace_steps: int = 0
    errors: list = field(default_factory=list)


class _NoLLM:
    available = False
    tokens_in = tokens_out = calls = 0
    def usage(self): return {}


def _synthesize(fmt, local: Path, session: Session, title: str) -> bool:
    """Create a deliverable from REAL analysis state. Returns False when the state does not support it (nothing is invented)."""
    res, model = session.result, session.model
    if fmt in ("ifc", "dxf"):
        if model is None:
            return False
        if fmt == "ifc":
            from engineering_agent.core.model import export_ifc
            export_ifc(model, local)
        else:
            D.write_dxf(local, model)
        return True
    if res is None:
        return False
    md = build_report(res, title, store=session.store, rule_set_version=session.engine.registry.rule_set_version())
    note = "Auto-generated from the engineering analysis because the agent did not write this file itself."
    if fmt in ("md", "txt"):
        D.write_text(local, note + "\n\n" + md)
    elif fmt == "json":
        D.write_json(local, result_to_dict(res))
    elif fmt == "pdf":
        D.write_pdf(local, title, [note, ""] + md.replace("|", " ").splitlines())
    elif fmt == "docx":
        D.write_docx(local, title, [note] + [("# " + l.lstrip("# ")) if l.startswith("#") else l for l in md.splitlines() if l.strip()])
    elif fmt == "csv":
        D.write_csv(local, [[e["id"], e["category"], e["severity"], ";".join(e["components"]), e["section"], e["description"], e["suggestion"]] for e in res.errors],
                    ["id", "category", "severity", "components", "section", "description", "suggestion"])
    elif fmt == "xlsx":
        D.write_xlsx(local, {"Checks": [["component", "check", "status", "calculated", "required", "unit", "standard"]] + [[c.component_id, c.name, c.status, c.calculated, c.required, c.unit, c.standard] for c in res.checks],
                             "Clearances": [["a", "b", "measured_mm", "required_mm", "status", "section"]] + [[k["a"], k["b"], k["measured_mm"], k["required_mm"], k["status"], k["section"]] for k in res.clearances],
                             "Errors": [["id", "category", "severity", "description", "suggestion"]] + [[e["id"], e["category"], e["severity"], e["description"], e["suggestion"]] for e in res.errors]})
    else:
        return False
    return True


class TaskRunner:
    def __init__(self, llm_factory=None, workspace_base=None, keep_workspace=False, max_agent_steps=80, log=lambda *a: None):
        """llm_factory(guard, on_usage) -> model client, or None to build the injected-model client from the environment."""
        self.llm_factory, self.ws_base, self.keep, self.max_steps = llm_factory, workspace_base, keep_workspace, max_agent_steps

    # ------------------------------------------------------------------------------------------ main
    def run(self, ctx: TaskContext, env: RemoteEnv, guard: Guard, hooks: Hooks | None = None) -> RunResult:
        hooks = hooks or Hooks()
        t0, out = time.monotonic(), RunResult()
        ws = Workspace(self.ws_base, keep=self.keep)
        clients, session, agent, plan = [], None, None, None
        monitor = ExecutionMonitor(ctx.session_id, guard.deadline, None, hooks.log, clock=guard.deadline.clock, workspace=str(ws.root))      # task id, timer, deadline, initial state
        progress = Progress(hooks.final, ctx.session_id)
        coach = TimeCoach(guard.deadline, monitor)
        out.timings["initial_state"] = monitor.initial_state
        try:
            monitor.stage("analysis"); progress.update(stage="analysis")
            # 1/2 inventory + plan -----------------------------------------------------------------------------------------
            files, out.inventory = self._inventory(ctx, env, out)
            plan = plan_task(ctx.instruction, [f.path for f in files], ())
            deliverables = []
            for d in plan.deliverables:
                try:
                    deliverables.append({**d, "path": ctx.resolve(d["path"])})
                except PathError as e:
                    out.errors.append(f"deliverable path rejected: {d['path']!r} ({e})")
            plan.deliverables = deliverables
            out.plan = plan.to_dict()
            monitor.budget = ExecutionBudget.plan(guard.deadline.total_s, plan)                                   # stage targets scaled to this task
            out.timings["stage_targets_s"] = {k: round(v, 1) for k, v in monitor.budget.targets.items()}
            hooks.log(f"plan: {plan.discipline}, pipeline {plan.pipeline}, {len(files)} input files, {len(deliverables)} deliverable(s)")      # counts only: task content is never logged
            session = Session(out_dir=ws.outputs, input_dir=ws.inputs)

            # 3 pre-analysis (deterministic engineering core) --------------------------------------------------------------
            monitor.stage("processing"); progress.update(stage="processing")
            pre = self._pre_analysis(plan, files, env, ws, session, guard)
            out.manifest.notes.extend(pre.get("notes", []))
            if pre.get("summary"):
                hooks.log("pre-analysis completed"); progress.update(pre=pre["summary"])

            # 4 agent -----------------------------------------------------------------------------------------------------------
            try:
                if self.llm_factory:
                    llm = self.llm_factory(guard, hooks.usage)
                elif configured():
                    llm = ResilientLLM(guard, on_usage=hooks.usage)
                else:
                    raise ModelConfigError("no model is configured: the evaluator injects MODEL_NAME, MODEL_BASE_URL and MODEL_API_KEY; none were present, so the "
                                           "task could not be worked on by a model (deterministic engineering steps still ran)")
            except ModelConfigError as e:
                out.errors.append(str(e)); hooks.log(str(e)); llm = _NoLLM()
            checker = _RemoteAcceptance(plan, env, lambda path, state: progress.update(deliverable=(path, state)))
            agent = EngineeringAgent(session, llm, max_steps=self.max_steps, stop_check=guard.should_stop, acceptance_check=checker,
                                     extra_system=self._system_note(ctx, plan, pre), on_text=lambda t: progress.update(agent_text=t[:6000]),
                                     on_tool=lambda n, a, r: hooks.log(f"tool {n}: {'error' if r.startswith('{\"error\"') else 'ok'}, {len(r)} chars"),      # never the content itself
                                     offline_fallback=False, reraise=(CancelledError, DeadlineExceeded, ModelError), nudge=coach.message)
            add_task_tools(agent.tools, env, ctx, ws.outputs, hooks.log, time_cap=guard.deadline.usable_remaining)
            for cfg in ctx.mcp_servers:
                try:
                    c = connect(cfg, env, guard, ws.outputs / "_mcp", ctx.mcp_servers)
                    clients.append(c); added = attach_mcp_tools(agent.tools, c)
                    hooks.log(f"MCP server {c.name}: {len(c.tools)} tools ({'inline' if len(added) == len(c.tools) else 'search+call'})")
                except Exception as e:
                    if type(e).__name__ in ("CancelledError", "DeadlineExceeded"):
                        raise
                    out.errors.append(f"MCP server {cfg.get('name', '?')} unavailable: {e}")
            t1 = time.monotonic()
            task_text = self._task_text(ctx, plan, pre)
            try:
                res = agent.run(task_text, []) if getattr(llm, "available", False) else {"answer": ""}      # no model: no agent loop (and no demo router)
                out.summary = res.get("answer", "")
            except (CancelledError, DeadlineExceeded) as e:
                out.status, out.summary = ("cancelled" if isinstance(e, CancelledError) else "partial"), f"stopped: {e}"
            except ModelError as e:
                out.status, out.errors = "partial", out.errors + [f"model unavailable: {e}"]
            out.timings["agent_s"] = round(time.monotonic() - t1, 3)
            out.usage = llm.usage() if hasattr(llm, "usage") else {}
            out.trace_steps = len(agent.trace)

            # 5/6 collect + verify (may use the wrap-up reserve; skipped entirely after cancellation) --------------------------
            if guard.cancel.cancelled:
                out.status = "cancelled"
                out.summary = out.summary or "cancelled by the evaluator"
            else:
                if guard.deadline.in_reserve():
                    monitor.stage("protection"); progress.update(stage="deadline protection: wrap-up only")      # working time is over: only verify/deliver
                monitor.stage("verification"); progress.update(stage="verification")
                self._collect(plan, env, ws, session, out, hooks, guard)
                monitor.stage("submission"); progress.update(stage="submission")
        except CancelledError as e:
            out.status, out.summary = "cancelled", f"cancelled: {e}"
        except DeadlineExceeded as e:
            out.status, out.summary = "partial", f"deadline: {e}"
        except Exception as e:
            out.status, out.errors = "error", out.errors + [f"{type(e).__name__}: {e}"]
        finally:
            for c in clients:
                c.close()
            out.timings["total_s"] = round(time.monotonic() - t0, 3)
            out.timings["stages_s"] = monitor.timings()
            hooks.log(monitor.summary())
            out.manifest.notes.append(monitor.summary())
            if out.status == "done" and plan and plan.deliverables and not out.manifest.all_ok():
                out.status = "partial"
            out.final_message = self._final_message(out, plan)
            if out.status == "cancelled":                       # nothing could be re-verified after a cancel: report what the ledger last saw
                out.final_message = (out.final_message + "\n" + progress.compose())[:15000]
            try:
                if ws.root.exists():
                    (ws.outputs / "delivery_manifest.json").write_text(out.manifest.to_json(), encoding="utf-8")
            except OSError:
                pass
            ws.cleanup()
        return out

    # ------------------------------------------------------------------------------------------ stages
    def _inventory(self, ctx, env, out):
        roots = [ctx.workdir]
        for m in ABS_DIR.finditer(ctx.instruction):
            p = posixpath.normpath(m.group(1))
            if p != "/" and not any(p == r or p.startswith(r.rstrip("/") + "/") for r in roots) and len(roots) < 6 and not PurePosixPath(p).suffix:
                roots.append(p)
        files, seen = [], set()
        for r in roots:
            try:
                for f in env.list_files(r):
                    if f.path not in seen:
                        seen.add(f.path); files.append(f)
            except (RemoteError, PathError) as e:
                out.errors.append(f"listing {r} failed: {e}")
            except CancelledError:
                raise
        return files, {"roots": roots, "files": len(files), "bytes": sum(f.size for f in files)}

    def _pre_analysis(self, plan: TaskPlan, files, env, ws: Workspace, session: Session, guard) -> dict:
        if plan.pipeline not in ("cad3d", "ifc_generate"):
            return {}
        from engineering_agent.agent.tools import build_tools
        notes, tools = [], build_tools(session)
        for f in files:
            if PurePosixPath(f.path.lower()).suffix not in (".ifc", ".obj", ".stl", ".json") or f.size > READ_CAP:
                continue
            if guard.should_stop():                                  # out of time (or cancelled): skip optional work, keep wrap-up possible
                notes.append("pre-analysis skipped: no time left"); break
            try:
                local = ws.local_for_input(f.path); local.parent.mkdir(parents=True, exist_ok=True)
                data = env.read_file(f.path, READ_CAP); local.write_bytes(data)
            except (RemoteError, PathError) as e:
                notes.append(f"pre-analysis: could not fetch {f.path}: {e}"); continue
            if local.suffix.lower() == ".json" and b'"objects"' not in data[:200000]:
                continue
            r = tools["import_model"].fn(str(local))
            if r.get("state") != "READY_FOR_ANALYSIS":
                notes.append(f"pre-analysis: {f.path}: {r.get('state')} - {r.get('message')}"); continue
            a = tools["analyse_model"].fn()
            return {"summary": f"{f.path}: {a['final_status']}; {a['summary']['total_components']} components, {a['summary']['geometric_clashes']} clashes, "
                               f"{a['summary']['clearance_violations']} clearance violations, {a['errors']} findings", "notes": notes}
        return {"notes": notes}

    @staticmethod
    def _system_note(ctx, plan, pre) -> str:
        return ("PLE TASK RULES: the task's files and deliverables live in the TASK CONTAINER (use task_bash / task_list_files / task_read_file / "
                "task_write_file). The engineering tools run on a LOCAL scratch workspace: use task_fetch to bring a file there and task_push to send a "
                "generated file back. Deliverables must exist at EXACTLY the paths the instruction names; verify them (re-read) before you finish. "
                "Follow the instruction literally. Do not claim a file exists unless you saw it. If something cannot be done or data is missing, say so plainly. "
                f"Task workdir: {ctx.workdir}. Time budget: about {int(ctx.budget_s())} s in total.")

    @staticmethod
    def _task_text(ctx, plan, pre) -> str:
        extra = [f"\n\n--- harness notes (the instruction above is verbatim) ---", f"Discipline guess: {plan.discipline}; pipeline: {plan.pipeline}"]
        if plan.deliverables:
            extra.append("Deliverables detected: " + ", ".join(d["path"] for d in plan.deliverables))
        if plan.standards:
            extra.append("Standards named: " + ", ".join(plan.standards))
        if plan.unknowns:
            extra.append("Unresolved (take from the input files, do not assume): " + "; ".join(plan.unknowns))
        if pre.get("summary"):
            extra.append("Deterministic pre-analysis already ran: " + pre["summary"])
        if ctx.mcp_servers:
            extra.append("MCP servers available: " + ", ".join(str(s.get("name")) for s in ctx.mcp_servers) + " (their tools are named mcp__<server>__<tool>)")
        return ctx.instruction + "\n".join(extra)

    def _collect(self, plan: TaskPlan, env, ws: Workspace, session: Session, out: RunResult, hooks, guard: Guard):
        verify_dir = ws.root / "verify"; verify_dir.mkdir(exist_ok=True)
        for d in plan.deliverables:
            fmt, remote = d["format"], d["path"]
            e = out.manifest.entry(remote, fmt)
            try:
                guard.cancel.raise_if_cancelled()
                data = self._remote_bytes(env, remote)
                if data is None:                                                           # not written by the agent: local twin, then synthesis
                    twin = next((p for p in ws.outputs.rglob(PurePosixPath(remote).name) if p.is_file() and "_mcp" not in p.parts), None)
                    if twin is None and fmt in D.FORMATS and session is not None:
                        twin = ws.outputs / "_synth" / PurePosixPath(remote).name; twin.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            if not _synthesize(fmt, twin, session, f"{plan.discipline.title()} engineering deliverable"):
                                twin = None
                        except Exception as ex:
                            e.errors.append(f"synthesis failed: {type(ex).__name__}: {ex}"); twin = None
                    if twin is not None and twin.is_file() and twin.stat().st_size > 0:
                        env.write_file(remote, twin.read_bytes()); data = self._remote_bytes(env, remote)
                        e.details["origin"] = "local twin/synthesised from real analysis"
                if data is None:
                    e.write_status = "UNSUPPORTED" if fmt == "step" else "NOT_WRITTEN"
                    e.errors.append("not found in the task container and nothing real to create it from" if fmt != "step" else "no trustworthy STEP exporter in this project")
                    continue
                local = verify_dir / PurePosixPath(remote).name
                local.write_bytes(data)
                D.record(out.manifest, remote, fmt, local)
                e.write_status = "WRITTEN_REMOTE"
                e.generated_path = remote
                hooks.log(f"deliverable verified: {e.validation_status} ({e.size} bytes)")
            except CancelledError:
                raise
            except (RemoteError, PathError) as ex:
                e.write_status, e.errors = "WRITE_FAILED", e.errors + [f"{type(ex).__name__}: {ex}"]

    @staticmethod
    def _remote_bytes(env, remote):
        """File bytes, or None when the file does not exist (decided by `test -e`, not by an error message's wording)."""
        try:
            return env.read_file(remote, READ_CAP)
        except RemoteError as e:
            r = env.exec(f"test -e {_sh(remote)}", None, 20)
            if r.exit_code != 0:
                return None
            raise RemoteError(f"{remote} exists but could not be read: {e}")

    @staticmethod
    def _final_message(out: RunResult, plan) -> str:
        lines = [out.summary.strip()[:5000] or "Work finished." if out.status in ("done", "partial") else (out.summary.strip() or f"Task {out.status}.")]
        if out.manifest.entries:
            lines.append("\nDELIVERABLES (verified in the task container):")
            for e in out.manifest.entries:
                ok = e.write_status == "WRITTEN_REMOTE"
                lines.append(f"- {e.requested_path}: " + (f"present, {e.size} bytes, validation {e.validation_status}" if ok else f"NOT delivered ({e.write_status})")
                             + (f" - {'; '.join(e.errors)[:200]}" if e.errors else ""))
        for n in out.manifest.notes:
            lines.append(f"Note: {n}")
        for er in out.errors[:5]:
            lines.append(f"Issue: {er[:300]}")
        return "\n".join(lines)[:15000]


class _RemoteAcceptance:
    """True when every planned deliverable exists in the container and validates; cheap (stat first, download only when it changed)."""

    def __init__(self, plan: TaskPlan, env, on_valid=None):
        self.plan, self.env, self.cache, self.on_valid = plan, env, {}, on_valid

    def __call__(self):
        if not self.plan.deliverables:
            return False
        for d in self.plan.deliverables:
            if d["format"] not in D.VALIDATORS:
                return False
            try:
                r = self.env.exec(f"stat -c '%s:%Y' {_sh(d['path'])} 2>/dev/null", None, 20)
            except Exception:
                return False
            key = r.stdout.strip()
            if r.exit_code != 0 or not key:
                return False
            if self.cache.get(d["path"], (None, None))[0] != key:
                try:
                    data = self.env.read_file(d["path"], READ_CAP)
                except RemoteError:
                    return False
                tmp = Path(__import__("tempfile").mkdtemp()) / PurePosixPath(d["path"]).name
                tmp.write_bytes(data)
                ok = D.validate_file(tmp, d["format"])[0] if d["format"] != "ifc" else D.validate_ifc(tmp, False)[0]
                self.cache[d["path"]] = (key, ok)
                if self.on_valid:
                    self.on_valid(d["path"], "VALID" if ok else "INVALID")                # intermediate state is preserved in the progress ledger
            if not self.cache[d["path"]][1]:
                return False
        return True


def _sh(s):
    return "'" + str(s).replace("'", "'\\''") + "'"
