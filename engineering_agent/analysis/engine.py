"""SECTIONS 10, 13, 15, 17 - divide-and-conquer verification engine.

HOW IT WORKS (follows the master processing logic of spec section 15)
    1. Classify objects, pick a section size, segment the model into the matrix.
    2. Scan 3x3x3 neighbourhoods, merge fragments into components (SM), reconstruct bounds.
    3. Run each component through its discipline module(s). Every check gets a `section_id`:
       the section containing the member's governing point (mid-length), so a failure is traced
       to an exact section M<q1,q2,q3> (spec 10.3).
    4. Clearance/clash checks run only on neighbourhood candidate pairs (spec 17.2).
    5. Per-section verdicts are derived from the checks + clearances located in that section;
       component verdicts combine all their sections (one failing section fails the component);
       the model verdict also needs the cross-discipline conflict stage to pass (spec 10.4) and
       is NEVER "verified" if checks used illustrative data or are missing (-> REQUIRES_REVIEW /
       INCOMPLETE).
    6. Errors + correction suggestions are generated; `revalidate()` re-runs only changed
       objects (per-object hashes) and reports RESOLVED / NEW_CONFLICT_DETECTED (spec 13).
    The original CadModel is never mutated: `apply_modification` returns a NEW version.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field

from ..core import states as S
from ..core.geometry import PipeShape
from ..core.model import CadModel, _shape_to_dict
from ..data.reference import ReferenceData
from ..disciplines.civil import CivilModule
from ..disciplines.electrical import ElectricalModule
from ..disciplines.machine_design import MachineDesignModule
from ..disciplines.mechanical import MechanicalModule
from ..disciplines.structural import StructuralModule
from ..spatial.matrix import segment_model
from ..spatial.scan import scan_and_merge
from .classify import classify
from .clearance import evaluate_pairs
from ..rules.registry import RuleRegistry
from .errors import errors_from_results
from .global_checks import run_global_checks

MODULES = {m.discipline: m for m in (StructuralModule(), CivilModule(), ElectricalModule(), MechanicalModule(), MachineDesignModule())}
MAX_CELLS = 400_000


@dataclass
class AnalysisResult:
    model: CadModel
    matrix: object
    components: dict
    groups: dict
    classification: dict
    checks: list
    clearances: list
    conflicts: list
    errors: list
    section_status: dict
    component_status: dict
    failed_sections: dict
    final_status: str
    state_history: list
    summary: dict
    object_hashes: dict
    cell_mm: float
    reused: dict = field(default_factory=dict)       # what incremental analysis re-used (spec 17.3)
    ref_version: str = ""


def object_hash(obj) -> str:
    d = {"s": _shape_to_dict(obj.shape), "p": obj.properties, "t": obj.obj_type, "m": obj.material, "c": obj.connects_to, "n": obj.name}
    return hashlib.sha1(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()


def governing_point(obj):
    """Where a member's governing check is evaluated: mid-length of a pipe/cable, else box centre."""
    if isinstance(obj.shape, PipeShape):
        pts, total, acc = obj.shape.points, obj.shape.length, 0.0
        for a, b in zip(pts, pts[1:]):
            seg = math.dist(a, b)
            if acc + seg >= total / 2 and seg:
                t = (total / 2 - acc) / seg
                return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))
            acc += seg
    return obj.aabb().center


def choose_cell(model, ref, classification) -> float:
    """Section size: >= largest clearance rule among present type pairs (so every pair that could
    violate a rule lands in the same/adjacent section), >= 1 m, grown if the matrix would be huge."""
    types = sorted({v["type"] for v in classification.values()})
    need = 0.0
    for i, ta in enumerate(types):
        for tb in types[i:]:
            r = ref.clearance_rule(ta, tb)         # `ref` here is the RuleRegistry
            need = max(need, float(r.thresholds["min_mm"]) if r else 0.0)
    b = model.bounds().size
    cell = max(1000.0, need / 2.0001, max(b) / 40.0)       # radius search below covers the rest (plan 6.4)
    while (b[0] / cell + 1) * (b[1] / cell + 1) * (b[2] / cell + 1) > MAX_CELLS:
        cell *= 1.5
    return cell, need


class Engine:
    def __init__(self, ref: ReferenceData | None = None):
        self.ref = ref or ReferenceData()
        self.registry = RuleRegistry.from_reference(self.ref)      # versioned rules (plan 11)

    def load_rule_pack(self, path) -> int:
        """Load a project rule pack (JSON); its rules override illustrative defaults of equal specificity."""
        return self.registry.load_pack(path)

    # ------------------------------------------------------------------ main pipeline
    def analyse(self, model: CadModel, cell_mm: float | None = None, previous: AnalysisResult | None = None, scope=None) -> AnalysisResult:
        sm = S.StateManager()
        sm.to(S.IMPORTING, "import", "model supplied by caller"); sm.to(S.VALIDATING, "validation")
        if not model.objects:
            sm.to(S.FAILED, "validation", "no objects"); raise ValueError("model has no objects")
        ref_version = hashlib.sha1(json.dumps([self.ref.cable_table, self.ref.materials, self.registry.rule_set_version()], sort_keys=True, default=str).encode()).hexdigest()[:10]
        objs = model.by_id()
        hashes = {o.id: object_hash(o) for o in model.objects}
        if previous and previous.object_hashes == hashes and previous.ref_version == ref_version:
            previous.reused = {"whole_model": True}               # nothing changed -> reuse everything
            return previous
        classification = {o.id: classify(o) for o in model.objects}     # pure function, cheap; formal state recorded later
        auto_cell, need_mm = choose_cell(model, self.registry, classification)
        cell = cell_mm or auto_cell
        sm.to(S.SEGMENTING, "segmentation"); matrix = segment_model(model, cell)
        radius = matrix.cells_for_radius(need_mm)                  # plan 6.4: search radius derived from required clearance
        sm.to(S.SCANNING, "neighbourhood scan"); scan = scan_and_merge(model, matrix, radius_cells=radius)
        sm.to(S.DETECTING, "component detection"); sm.to(S.MERGING, "component merging"); sm.to(S.RECONSTRUCTING, "reconstruction")
        sm.to(S.ANALYSING, "section analysis"); sm.to(S.CLASSIFYING, "classification")
        components = scan.components
        unclassified = [cid for cid, c in components.items() if classification[c.object_id]["discipline"] == "UNCLASSIFIED"]
        sm.to(S.VERIFYING, "discipline verification")

        # --- discipline checks (re-use previous results for unchanged objects) ---------------
        changed = {oid for oid, h in hashes.items() if not previous or previous.object_hashes.get(oid) != h or previous.ref_version != ref_version}
        prev_checks = {}
        if previous:
            for c in previous.checks:
                if c.discipline == "GLOBAL":       # system-level checks are ALWAYS recomputed (they depend on other objects)
                    continue
                prev_checks.setdefault(c.component_id, []).append(c)
        checks, reused_objs = [], 0
        for cid, comp in components.items():
            oid, cls = comp.object_id, classification[comp.object_id]
            if oid not in changed and oid in prev_checks and scope is None:
                checks += prev_checks[oid]; reused_objs += 1; continue
            discs = [cls["discipline"]] + cls["secondary"] if cls["discipline"] != "UNCLASSIFIED" else []
            primary = MODULES.get(cls["discipline"])
            if primary is None:
                continue
            obj = objs[oid]
            obj_for_check = obj if obj.obj_type == cls["type"] else _retyped(obj, cls["type"])
            gp = "M<%d,%d,%d>" % matrix.index_of(governing_point(obj))
            try:
                results = primary.analyse(obj_for_check, self.ref)
            except Exception as e:                    # plan 11.2: a check that cannot run reliably is ERROR, never PASS
                from ..disciplines.base import CheckResult
                results = [CheckResult(cid, cls["discipline"], "check_execution", S.ERROR, message=f"{type(e).__name__}: {e}")]
            for r in results:
                r.section_id = r.section_id or gp
                r.component_id = cid
                checks.append(r)
            checks += self._rule_pack_checks(obj, cid, cls, gp)         # data-defined project rules (plan 11)

        # --- clearance & conflicts on candidate pairs only -----------------------------------
        sm.to(S.CLASH_CHECKING, "clearance")
        clearances, conflicts = evaluate_pairs(model, matrix, scan, classification, self.registry, previous if previous and previous.ref_version == ref_version else None, frozenset(changed))
        reused_pairs = sum(1 for k in clearances if k["a"] not in changed and k["b"] not in changed) if previous else 0

        # --- global / connected-system verification (plan 8.4) -----------------------------------
        checks += run_global_checks(model, classification, checks)

        # --- errors / verdicts ------------------------------------------------------------------
        errors = errors_from_results(checks, clearances, conflicts, classification, unclassified)
        uniq = {}
        for e in errors:                                   # clearance + conflict can describe the same pair: keep the later (richer) record
            uniq[e["key"] or e["id"]] = e
        errors = list(uniq.values())
        section_status, component_status, failed_sections = self._verdicts(matrix, components, classification, checks, clearances, unclassified)
        final = self._final_status(checks, clearances, errors, unclassified)
        if errors:
            sm.to(S.GENERATING_ERRORS, "errors"); sm.to(S.COMPLETED_WITH_ERRORS, "report")
        else:
            sm.to(S.COMPLETED, "report")
        summary = self._summary(matrix, components, scan, section_status, component_status, clearances, conflicts, errors, checks, unclassified)
        res = AnalysisResult(model, matrix, components, scan.groups, classification, checks, clearances, conflicts, errors, section_status,
                             component_status, failed_sections, final, sm.history, summary, hashes, cell,
                             {"objects_reused": reused_objs, "clearance_pairs_unchanged": reused_pairs, "changed_objects": sorted(changed)} if previous else {},
                             ref_version)
        return res

    def _rule_pack_checks(self, obj, cid, cls, gp):
        from ..disciplines.base import CheckResult
        out = []
        for rule in self.registry.applicable(cls["type"], cls["discipline"]):
            state, val, req, msg = self.registry.execute_threshold(rule, obj)
            if state == S.NOT_APPLICABLE:
                continue
            out.append(CheckResult(cid, cls["discipline"], rule.rule_name, state, val, req, rule.thresholds.get("unit", ""), rule.citation(), msg,
                                   section_id=gp, rule_id=rule.rule_id, rule_version=rule.version, rule_status=rule.validation_status))
        return out

    # ------------------------------------------------------------------ verdict logic (spec 10)
    def _verdicts(self, matrix, components, classification, checks, clearances, unclassified):
        by_section = {}
        def put(q, kind, cid): by_section.setdefault(q, []).append((kind, cid))
        for c in checks:
            put(c.section_id, c.status, c.component_id)
        for k in clearances:
            put(k["section"], {S.GEOMETRIC_CLASH: S.FAIL, S.CLEARANCE_VIOLATION: S.FAIL, S.CLEARANCE_STANDARD_MISSING: S.NOT_VERIFIED, S.CLEARANCE_VALID: S.PASS, S.INTENTIONAL_INTERSECTION: S.PASS}.get(k["status"], S.WARNING), k["a"])
        section_status = {}
        for sec in matrix.occupied():
            kinds = [k for k, _ in by_section.get(sec.id, [])]
            if S.FAIL in kinds:
                st = "SECTION_FAILED"
            elif S.ERROR in kinds:
                st = "SECTION_ERROR"
            elif S.INCOMPLETE in kinds:
                st = "SECTION_INCOMPLETE"
            elif not kinds:
                st = "SECTION_NOT_CHECKED"          # honest: nothing was verified here
            elif S.REVIEW_REQUIRED in kinds or S.WARNING in kinds:
                st = "SECTION_PROVISIONAL"
            else:
                st = "SECTION_VERIFIED"
            sec.verification = st; section_status[sec.id] = st
        component_status, failed_sections = {}, {}
        checks_by, bad_clr_by = {}, {}                              # index once instead of scanning all checks per component
        for c in checks:
            checks_by.setdefault(c.component_id, []).append(c)
        for k in clearances:
            if k["status"] in (S.GEOMETRIC_CLASH, S.CLEARANCE_VIOLATION):
                bad_clr_by.setdefault(k["a"], []).append(k); bad_clr_by.setdefault(k["b"], []).append(k)
        for cid, comp in components.items():
            mine = checks_by.get(cid, [])
            clr = bad_clr_by.get(cid, [])
            bad = {c.section_id for c in mine if c.status == S.FAIL} | {k["section"] for k in clr}
            if bad:
                component_status[cid], failed_sections[cid] = "COMPONENT_FAILED", sorted(bad)
            elif cid in unclassified:
                component_status[cid] = "COMPONENT_REQUIRES_REVIEW"
            elif any(c.status == S.ERROR for c in mine):
                component_status[cid] = "COMPONENT_ERROR"
            elif any(c.status == S.INCOMPLETE for c in mine):
                component_status[cid] = "COMPONENT_INCOMPLETE"
            elif any(c.status in (S.REVIEW_REQUIRED, S.WARNING) for c in mine):
                component_status[cid] = "COMPONENT_PROVISIONAL"
            elif mine:
                component_status[cid] = "COMPONENT_VERIFIED"
            else:
                component_status[cid] = "COMPONENT_NOT_CHECKED"
        return section_status, component_status, failed_sections

    def _final_status(self, checks, clearances, errors, unclassified):
        if any(c.status == S.FAIL for c in checks) or any(k["status"] in (S.GEOMETRIC_CLASH, S.CLEARANCE_VIOLATION) for k in clearances):
            return S.MODEL_FAILED_VERIFICATION
        if any(c.status == S.ERROR for c in checks):
            return S.MODEL_ANALYSIS_FAILED
        if any(c.status == S.INCOMPLETE for c in checks) or any(k["status"] == S.CLEARANCE_STANDARD_MISSING for k in clearances):
            return S.MODEL_INCOMPLETE
        if unclassified or any(c.status in (S.REVIEW_REQUIRED, S.WARNING) for c in checks) or any(k.get("rule_source") == "illustrative" for k in clearances):
            return S.MODEL_REQUIRES_REVIEW
        return S.MODEL_VERIFIED

    def _summary(self, matrix, components, scan, section_status, component_status, clearances, conflicts, errors, checks, unclassified):
        cnt = lambda d, v: sum(1 for x in d.values() if x == v)
        return {"total_sections": len(matrix.sections), "occupied_sections": len(matrix.occupied()), "section_grid": matrix.dims,
                "total_components": len(components), "connected_component_groups": sum(1 for g in scan.groups.values() if len(g) > 1),
                "verified_sections": cnt(section_status, "SECTION_VERIFIED"), "failed_sections": cnt(section_status, "SECTION_FAILED"),
                "provisional_sections": cnt(section_status, "SECTION_PROVISIONAL"), "verified_components": cnt(component_status, "COMPONENT_VERIFIED"),
                "failed_components": cnt(component_status, "COMPONENT_FAILED"), "unresolved_errors": len(errors),
                "clearance_violations": sum(1 for k in clearances if k["status"] == S.CLEARANCE_VIOLATION),
                "geometric_clashes": sum(1 for k in clearances if k["status"] == S.GEOMETRIC_CLASH),
                "interdisciplinary_conflicts": sum(1 for k in conflicts if k["cross_discipline"]),
                "unclassified_components": len(unclassified), "empty_neighbour_checks_skipped": scan.empty_neighbours}

    # ------------------------------------------------------------------ SECTION 13 corrections / revalidation
    def apply_modification(self, model: CadModel, object_id: str, translate=None, set_properties=None, approved_by: str = ""):
        """Return (new_model, record). The ORIGINAL model is untouched (spec 12.4 / 20)."""
        if not approved_by:
            raise PermissionError("Modifications require an approver; none applied (spec 12.4).")
        new = model.clone()
        obj = new.by_id().get(object_id)
        if obj is None:
            raise KeyError(object_id)
        before = _shape_to_dict(obj.shape)
        if translate:
            obj.shape = _translated(obj.shape, translate)
        if set_properties:
            obj.properties.update(set_properties)
        rec = {"component_id": object_id, "previous_geometry": before, "modified_geometry": _shape_to_dict(obj.shape),
               "translate": translate, "set_properties": set_properties, "approved_by": approved_by, "status": "MODIFICATION_APPLIED",
               "from_version": model.version, "to_version": new.version}
        return new, rec

    def revalidate(self, previous: AnalysisResult, new_model: CadModel):
        """Re-run affected parts and diff the error sets (spec 13.2)."""
        res = self.analyse(new_model, cell_mm=previous.cell_mm, previous=previous)
        old = {e["key"]: e for e in previous.errors}
        new = {e["key"]: e for e in res.errors}
        diff = {"resolved": sorted(set(old) - set(new)), "unresolved": sorted(set(old) & set(new)), "new_conflicts": sorted(set(new) - set(old))}
        res.reused = dict(res.reused, revalidation=diff)
        return res, diff


def _retyped(obj, new_type):
    import copy
    o = copy.copy(obj); o.obj_type = new_type
    return o


def _translated(shape, d):
    from ..core.geometry import AABB, BoxShape, MeshShape
    if shape.kind == "box":
        return BoxShape(AABB(tuple(a + b for a, b in zip(shape.box.lo, d)), tuple(a + b for a, b in zip(shape.box.hi, d))))
    if shape.kind == "pipe":
        return PipeShape([tuple(a + b for a, b in zip(p, d)) for p in shape.points], shape.radius)
    return MeshShape([tuple(a + b for a, b in zip(v, d)) for v in shape.vertices], shape.triangles)
