"""Execution management for the competition's per-task limit (6 hours): stage budgets, monitoring, time coaching, progress ledger.

HOW IT WORKS
    This module sits BESIDE the engineering core and the Deadline/Guard (deadline.py) - it never changes engineering algorithms or tolerances.
      * COMPETITION_TASK_LIMIT_S = 6 h. `capped_budget()` never plans beyond it (a task that declares no limit gets exactly 6 h).
      * `ExecutionBudget.plan(total_s, plan)` turns the planning model (15/30/90/90/45/30/20/60 minutes - which sum to 380, see below) into per-stage TARGETS scaled to the
        real budget and re-weighted by task type (a calculations-only task needs less spatial analysis, a 3D task more). Targets are soft: they drive
        warnings and coaching only. The HARD guarantees stay in Deadline: the wrap-up reserve is never spent on new work, model/exec/MCP timeouts are
        clamped to the time left, cancellation stops everything.
      * `ExecutionMonitor` records the task id, the start, every stage transition (elapsed/remaining, resource snapshot: RSS, threads, free disk),
        flags a stage that exceeds 1.5x its target (log + coaching - it never kills engineering work, correctness first), and produces a one-line summary.
      * `TimeCoach` returns short time notices for the model at 50 / 75 / 90 % of the usable time and when the wrap-up begins, so it prioritises
        deliverables and verification instead of discovering the deadline when it is already over.
      * `Progress` is the ledger that keeps `session.final_message` current: stage line, last agent text and the deliverables last SEEN valid -
        so a cancelled or timed-out task still reports truthful intermediate state.
    "Elapsed/limit" figures here are measurements of the harness's own clock; compliance with the 6-hour limit can only be shown by an actual run.
"""
from __future__ import annotations

import os
import shutil
import threading
import time
from dataclasses import dataclass, field

COMPETITION_TASK_LIMIT_S = 6 * 3600.0

# planning model from the integration brief, kept AS GIVEN. NOTE: these minutes add up to 380 (6 h 20 min), not 360 - the brief's own total is off by 20 minutes.
# They are therefore used as RELATIVE WEIGHTS: `ExecutionBudget.plan` normalises them so the targets always sum to exactly the real budget (each x 360/380 at 6 h).
STAGE_MINUTES = {"interpretation": 15, "input_preparation": 30, "spatial_analysis": 90, "engineering_calculations": 90,
                 "error_correction": 45, "final_verification": 30, "artifact_generation": 20, "safety_margin": 60}
# which workflow stage of the runner each planning stage belongs to
WORKFLOW = {"initialisation": [], "analysis": ["interpretation", "input_preparation"], "processing": ["spatial_analysis", "engineering_calculations", "error_correction"],
            "verification": ["final_verification"], "protection": ["safety_margin"], "submission": ["artifact_generation"]}
OVERRUN_FACTOR = 1.5


def capped_budget(declared_s: float | None) -> float:
    """The budget to plan with: the declared time left, never more than the 6-hour competition limit; 6 h when nothing is declared."""
    if declared_s is None:
        return COMPETITION_TASK_LIMIT_S
    return max(0.0, min(float(declared_s), COMPETITION_TASK_LIMIT_S))


@dataclass
class ExecutionBudget:
    total_s: float
    targets: dict = field(default_factory=dict)          # planning stage -> seconds

    @classmethod
    def plan(cls, total_s: float, plan=None) -> "ExecutionBudget":
        w = {k: float(v) for k, v in STAGE_MINUTES.items()}
        pipeline = getattr(plan, "pipeline", "calc_report")
        if pipeline in ("cad3d", "ifc_generate"):
            w["spatial_analysis"] *= 1.3; w["engineering_calculations"] *= 0.9
        else:                                            # calculations / reports: little spatial work, more calculation and verification
            w["spatial_analysis"] *= 0.3; w["engineering_calculations"] *= 1.5; w["final_verification"] *= 1.3
        if getattr(plan, "deliverables", None) is not None and len(plan.deliverables) > 4:
            w["artifact_generation"] *= 1.5              # many deliverables need more writing/validation time
        scale = total_s / sum(w.values())
        return cls(total_s, {k: round(v * scale, 3) for k, v in w.items()})

    def target(self, stage: str) -> float:
        return self.targets.get(stage, 0.0)

    def workflow_target(self, workflow_stage: str) -> float:
        return sum(self.targets.get(s, 0.0) for s in WORKFLOW.get(workflow_stage, []))


def resource_snapshot(path: str | None = None) -> dict:
    """Cheap, dependency-free resource reading (Linux /proc); missing values are None, never guessed."""
    rss = None
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) // 1024
    except OSError:
        pass
    free = None
    try:
        free = shutil.disk_usage(path or os.environ.get("TMPDIR") or "/tmp").free // (1024 * 1024)
    except OSError:
        pass
    return {"rss_mb": rss, "threads": threading.active_count(), "free_disk_mb": free}


@dataclass
class StageRecord:
    stage: str
    started_s: float
    ended_s: float | None = None
    remaining_at_start_s: float = 0.0
    resources: dict = field(default_factory=dict)
    overrun: bool = False


class ExecutionMonitor:
    def __init__(self, task_id: str, deadline, budget: ExecutionBudget | None = None, log=lambda t: None, clock=time.monotonic, workspace: str | None = None):
        self.task_id, self.deadline, self.budget, self.log, self.clock, self.workspace = task_id or "unknown", deadline, budget, log, clock, workspace
        self.t0 = clock()
        self.stages: list[StageRecord] = []
        self.warnings: list[str] = []
        self.initial_state = {"task_id": self.task_id, "limit_s": round(deadline.total_s, 1), "reserve_s": round(deadline.reserve_s, 1),
                              "competition_limit_s": COMPETITION_TASK_LIMIT_S, "resources": resource_snapshot(workspace)}
        self.log(f"task {self.task_id}: started; budget {deadline.total_s:.0f}s (reserve {deadline.reserve_s:.0f}s of the {COMPETITION_TASK_LIMIT_S:.0f}s competition limit)")

    def now(self) -> float: return self.clock() - self.t0

    def stage(self, name: str):
        """Close the current stage and open `name` (workflow stage). Overruns of the soft target are recorded, not enforced."""
        t = self.now()
        if self.stages and self.stages[-1].ended_s is None:
            self._close(self.stages[-1], t)
        self.stages.append(StageRecord(name, t, None, self.deadline.remaining(), resource_snapshot(self.workspace)))
        self.log(f"stage {name}: elapsed {t:.1f}s, remaining {self.deadline.remaining():.0f}s")

    def _close(self, rec: StageRecord, t: float):
        rec.ended_s = t
        target = self.budget.workflow_target(rec.stage) if self.budget else 0.0
        if target and (t - rec.started_s) > OVERRUN_FACTOR * target:
            rec.overrun = True
            msg = f"stage {rec.stage} took {t - rec.started_s:.0f}s vs target {target:.0f}s"
            self.warnings.append(msg); self.log("WARNING " + msg)

    def finish(self):
        if self.stages and self.stages[-1].ended_s is None:
            self._close(self.stages[-1], self.now())

    def stage_over_target(self) -> bool:
        """True while the CURRENT stage has already used more than 1.5x its target (used for coaching, not for cutting work)."""
        if not self.stages or not self.budget or self.stages[-1].ended_s is not None:
            return False
        target = self.budget.workflow_target(self.stages[-1].stage)
        return bool(target) and (self.now() - self.stages[-1].started_s) > OVERRUN_FACTOR * target

    def timings(self) -> dict:
        self.finish()
        return {r.stage: round((r.ended_s or self.now()) - r.started_s, 3) for r in self.stages}

    def summary(self) -> str:
        t = self.timings()
        return (f"Execution: task {self.task_id}, {self.now():.1f}s used of {self.deadline.total_s:.0f}s (competition limit {COMPETITION_TASK_LIMIT_S:.0f}s); stages: " +
                ", ".join(f"{k} {v:.1f}s" for k, v in t.items()) + (f"; warnings: {'; '.join(self.warnings)}" if self.warnings else ""))


class TimeCoach:
    """Short time notices for the model; each threshold fires once."""
    THRESHOLDS = (0.5, 0.75, 0.9)

    def __init__(self, deadline, monitor: ExecutionMonitor | None = None):
        self.deadline, self.monitor, self.fired = deadline, monitor, set()
        self.usable_total = max(deadline.total_s - deadline.reserve_s, 1.0)

    def message(self) -> str | None:
        used = 1.0 - self.deadline.usable_remaining() / self.usable_total
        if self.deadline.in_reserve() and "reserve" not in self.fired:
            self.fired.add("reserve")
            return "TIME: the working time is over; only wrap-up remains. Do not start new work - finalize and verify the deliverables you already have."
        for th in self.THRESHOLDS:
            if used >= th and th not in self.fired:
                self.fired.add(th)
                left = int(self.deadline.usable_remaining() / 60)
                tail = {0.5: "Make sure every deliverable has at least a first complete version.", 0.75: "Prioritise finishing and verifying the deliverables over further refinement.",
                        0.9: "Write/finish the deliverables NOW and re-read them to verify."}[th]
                return f"TIME: about {left} minute(s) of working time remain ({int(th * 100)}% used). {tail}"
        if self.monitor and self.monitor.stage_over_target() and "slow" not in self.fired:
            self.fired.add("slow")
            return "TIME: this phase has taken much longer than planned. Check that you are not looping; move on to the next requirement and come back if time remains."
        return None


class Progress:
    """Keeps session.final_message truthful at all times (what was done, what was last verified)."""

    def __init__(self, publish, task_id=""):
        self.publish, self.task_id = publish, task_id
        self.stage, self.agent_text, self.deliverables, self.pre = "starting", "", {}, ""
        self._lock = threading.Lock()

    def update(self, stage=None, agent_text=None, deliverable=None, pre=None):
        with self._lock:
            if stage: self.stage = stage
            if agent_text: self.agent_text = agent_text
            if pre: self.pre = pre
            if deliverable: self.deliverables[deliverable[0]] = deliverable[1]
            self.publish(self.compose())

    def compose(self) -> str:
        parts = [self.agent_text.strip()[:4000]] if self.agent_text.strip() else []
        parts.append(f"[progress] stage: {self.stage}" + (f"; pre-analysis: {self.pre}" if self.pre else ""))
        if self.deliverables:
            parts.append("last verified deliverables: " + ", ".join(f"{p} ({s})" for p, s in self.deliverables.items()))
        else:
            parts.append("no deliverable has been verified yet")
        return "\n".join(parts)
