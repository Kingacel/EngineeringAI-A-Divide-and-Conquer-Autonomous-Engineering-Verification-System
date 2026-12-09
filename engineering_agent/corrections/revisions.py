"""PLAN SECTIONS 13 and 15 - model revisions, proposed changes, human approval, rollback, audit log.

HOW IT WORKS
    `ProjectStore` is the single place where project state lives:
      * revisions   - immutable snapshots (model + analysis) linked by parent_revision_id; the
                      original import is revision 1 and is never modified.
      * proposals   - `propose_change()` trial-runs the edit on a CLONE, re-runs affected checks
                      (changed objects, their cells, neighbours, connected systems, global checks)
                      and stores a before/after impact summary. Nothing is applied yet.
      * approval    - `approve()` needs an authorised role AND safety level >= 2; `reject()` closes it.
      * apply       - creates a NEW revision (parent = base); the previous revision is preserved.
      * rollback    - creates a new revision equal to an older one (history is never deleted).
      * audit       - every action appends an audit event (who, what, when, revision).
    Safety levels follow plan 13.2: 0 detect only, 1 recommend (default), 2 supervised edit,
    3 bounded automation (tiny non-safety-critical moves, zero new findings), 4 reserved/not implemented.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import time
from dataclasses import dataclass, field

from ..analysis.engine import Engine
from ..core.model import model_to_dict

APPROVER_ROLES = {"engineer", "reviewer", "lead_engineer"}
AUTO_MAX_TRANSLATE_MM = 100.0
AUTO_ALLOWED_DISCIPLINES = {"MECHANICAL", "CIVIL"}         # never structural/electrical (safety-critical)


@dataclass
class Revision:
    revision_id: str
    number: int
    parent_id: str | None
    model: object
    result: object = None
    checksum: str = ""
    note: str = ""
    imported_at: float = field(default_factory=time.time)


@dataclass
class ProposedChange:
    change_id: str
    revision_id: str
    proposed_by: str
    description: str
    operations: list
    affected_object_ids: list
    before_state: dict
    proposed_state: dict
    impact_summary: dict
    approval_status: str = "PROPOSED"        # PROPOSED | APPROVED | REJECTED | APPLIED
    approved_by: str = ""
    applied_revision_id: str = ""
    auto_eligible: bool = False


class ProjectStore:
    def __init__(self, name="project", jurisdiction="unspecified", engine: Engine | None = None, db=None):
        self.name, self.jurisdiction, self.engine, self.db = name, jurisdiction, engine or Engine(), db
        self.revisions: dict = {}
        self.changes: dict = {}
        self.audit: list = []
        self.safety_level = 1
        self._rev, self._chg = itertools.count(1), itertools.count(1)
        self.current_id: str | None = None

    # ---------------------------------------------------------------- audit
    def log(self, event_type, user="system", **data):
        ev = {"event_id": len(self.audit) + 1, "user": user, "project": self.name, "revision": data.pop("revision", self.current_id),
              "event_type": event_type, "event_data": data, "timestamp": time.time()}
        self.audit.append(ev)
        return ev

    # ---------------------------------------------------------------- revisions
    def add_revision(self, model, parent_id=None, note="", user="system") -> Revision:
        n = next(self._rev)
        checksum = hashlib.sha256(json.dumps(model_to_dict(model), sort_keys=True).encode()).hexdigest()[:16]
        rev = Revision(f"R{n}", n, parent_id, model, checksum=checksum, note=note)
        self.revisions[rev.revision_id] = rev
        self.current_id = rev.revision_id
        self.log("revision_created", user, revision=rev.revision_id, parent=parent_id, checksum=checksum, note=note)
        return rev

    def analyse(self, revision_id=None, **kw):
        rev = self.revisions[revision_id or self.current_id]
        parent = self.revisions.get(rev.parent_id)
        rev.result = self.engine.analyse(rev.model, previous=(parent.result if parent else None), **kw)
        self.log("analysis_run", revision=rev.revision_id, status=rev.result.final_status, rule_set=self.engine.registry.rule_set_version())
        return rev.result

    @property
    def current(self) -> Revision: return self.revisions[self.current_id]

    # ---------------------------------------------------------------- proposals (plan 13.1 steps 1-9)
    def _apply_ops(self, model, operations):
        m, touched = model, []
        for op in operations:
            m, _ = self.engine.apply_modification(m, op["object_id"], op.get("translate"), op.get("set_properties"), approved_by="trial-run")
            touched.append(op["object_id"])
        return m, touched

    def propose_change(self, operations, description="", proposed_by="ai-assistant", revision_id=None) -> ProposedChange:
        rev = self.revisions[revision_id or self.current_id]
        if rev.result is None:
            self.analyse(rev.revision_id)
        ids = rev.model.by_id()
        for op in operations:
            if op["object_id"] not in ids:
                raise KeyError(f"unknown object {op['object_id']}")        # proposals may only reference real model objects
        cand, touched = self._apply_ops(rev.model, operations)              # trial on a clone; original untouched
        res, diff = self.engine.revalidate(rev.result, cand)
        cells = sorted({c for oid in touched for comp in (res.components[oid], rev.result.components[oid]) for c in comp.sections})
        sys_ids = {ids[o].properties.get("system_id") for o in touched} - {None}
        disciplines = {res.classification[o]["discipline"] for o in touched}
        small = all(max(abs(v) for v in (op.get("translate") or [0, 0, 0])) <= AUTO_MAX_TRANSLATE_MM and not op.get("set_properties") for op in operations)
        impact = {"resolved": diff["resolved"], "still_open": diff["unresolved"], "new_findings": diff["new_conflicts"],
                  "affected_cells": len(cells), "connected_systems_rechecked": sorted(sys_ids), "global_checks_rerun": True,
                  "status_before": rev.result.final_status, "status_after": res.final_status,
                  "trade_offs": ("Introduces NEW findings - not recommended as-is." if diff["new_conflicts"] else "No new findings detected by current rules; rules marked draft/illustrative still need confirmation."),
                  "reused": res.reused}
        eligible = bool(small and not diff["new_conflicts"] and disciplines <= AUTO_ALLOWED_DISCIPLINES)
        before = {o: json.loads(json.dumps(model_to_dict(rev.model)["objects"][[x.id for x in rev.model.objects].index(o)]["shape"])) for o in touched}
        after = {o: model_to_dict(cand)["objects"][[x.id for x in cand.objects].index(o)]["shape"] for o in touched}
        ch = ProposedChange(f"CH{next(self._chg):03d}", rev.revision_id, proposed_by, description, operations, touched, before, after, impact, auto_eligible=eligible)
        self.changes[ch.change_id] = ch
        self.log("change_proposed", proposed_by, change=ch.change_id, affected=touched, resolved=len(diff["resolved"]), new=len(diff["new_conflicts"]))
        return ch

    # ---------------------------------------------------------------- approval / apply / rollback
    def approve(self, change_id, user, role):
        ch = self.changes[change_id]
        if self.safety_level < 2:
            raise PermissionError(f"Safety level {self.safety_level}: edits are recommendation-only. Raise to level 2 (supervised) to approve.")
        if role not in APPROVER_ROLES:
            raise PermissionError(f"Role '{role}' is not authorised to approve changes ({sorted(APPROVER_ROLES)}).")
        if ch.approval_status != "PROPOSED":
            raise ValueError(f"change is {ch.approval_status}")
        ch.approval_status, ch.approved_by = "APPROVED", user
        self.log("change_approved", user, change=change_id, role=role)
        return ch

    def reject(self, change_id, user, reason=""):
        ch = self.changes[change_id]; ch.approval_status = "REJECTED"
        self.log("change_rejected", user, change=change_id, reason=reason)
        return ch

    def apply(self, change_id, user="system"):
        ch = self.changes[change_id]
        if ch.approval_status != "APPROVED":
            raise PermissionError("Change is not approved; nothing applied.")
        base = self.revisions[ch.revision_id]
        new_model, _ = self._apply_ops(base.model, ch.operations)
        new_model.version = base.model.version + 1
        rev = self.add_revision(new_model, parent_id=base.revision_id, note=f"applied {change_id}: {ch.description}", user=user)
        self.analyse(rev.revision_id)                               # plan 13.1 step 13: rerun relevant checks
        ch.approval_status, ch.applied_revision_id = "APPLIED", rev.revision_id
        self.log("change_applied", user, change=change_id, new_revision=rev.revision_id, approved_by=ch.approved_by)
        return rev

    def auto_apply(self, change_id, user="bounded-automation"):
        """Level 3 only: pre-approved low-risk move (<=100 mm, MECHANICAL/CIVIL, no new findings)."""
        ch = self.changes[change_id]
        if self.safety_level < 3 or not ch.auto_eligible:
            raise PermissionError("Bounded automation not permitted (needs safety level 3 and an eligible low-risk change).")
        ch.approval_status, ch.approved_by = "APPROVED", f"policy:{user}"
        self.log("change_auto_approved", user, change=change_id)
        return self.apply(change_id, user)

    def rollback(self, revision_id, user="system"):
        old = self.revisions[revision_id]
        model = old.model.clone(version_bump=False); model.version = self.current.model.version + 1
        rev = self.add_revision(model, parent_id=self.current_id, note=f"rollback to {revision_id}", user=user)
        self.analyse(rev.revision_id)
        self.log("rollback", user, to=revision_id, new_revision=rev.revision_id)
        return rev

    def set_safety_level(self, level, user="system"):
        if level not in (0, 1, 2, 3):
            raise ValueError("levels 0-3 implemented; level 4 (high autonomy) is intentionally not available")
        self.safety_level = level; self.log("safety_level_changed", user, level=level)
