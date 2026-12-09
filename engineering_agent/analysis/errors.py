"""SECTION 12 - error records and correction recommendations.

HOW IT WORKS
    Failed checks, clearance violations and conflicts are turned into uniform error records
    (id, category, severity, components, section, discipline, measured, required, difference,
    standard, suggestion, state). `suggest_correction` applies known correction RULES only
    (e.g. move a clashing pipe by the deficiency, up-size a cable); where several fixes exist it
    lists alternatives with trade-offs, and where judgement is needed it asks for professional
    review. `auto_correctable` is True only for non-safety-critical geometric moves and the
    agent never applies even those without approval (spec 12.4).
"""
from __future__ import annotations

import itertools

from ..core import states as S

_ids = itertools.count(1)
CATEGORY = {"STRUCTURAL": "Structural Violation", "CIVIL": "Civil Engineering Violation", "ELECTRICAL": "Electrical Violation",
            "MECHANICAL": "Mechanical Violation", "MACHINE_DESIGN": "Machine Design Violation", "GLOBAL": "Global / System Verification Failure"}
SAFETY_CRITICAL = {"STRUCTURAL", "ELECTRICAL"}


def suggest_correction(kind, **kw):
    """Return (suggestion text, list_of_alternatives, auto_correctable, state)."""
    if kind in (S.HARD_CLASH, S.GEOMETRIC_CLASH, S.CLEARANCE_CONFLICT, S.CLEARANCE_VIOLATION, S.ACCESS_CONFLICT):
        move = kw.get("deficiency_mm", 0.0) + kw.get("overlap_pad_mm", 25.0)
        mover = kw.get("movable") or "the non-structural component"
        alts = [f"Re-route/shift {mover} by at least {move:.0f} mm (advantage: no structural change; drawback: may affect other services)",
                "Resize or penetrate the structural member with an engineer-approved opening/sleeve (advantage: keeps routing; drawback: needs structural review)"]
        if kw.get("structural"):
            return alts[0] + ". Do not alter structural members automatically.", alts, False, "CORRECTION_AVAILABLE"
        return alts[0], alts, False, "CORRECTION_AVAILABLE"
    if kind == "cable_size":
        return f"Increase conductor size to {kw.get('size')} mm2 (smallest table size meeting ampacity and voltage drop).", [], False, "CORRECTION_AVAILABLE"
    if kind == "insufficient_capacity":
        return "Increase member/equipment capacity or reduce the demand; select the revised size from the project catalogue.", [], False, "CORRECTION_AVAILABLE"
    if kind == "missing_data":
        return "Supply the missing input data listed in the description, then re-run the analysis.", [], False, "DATA_REQUESTED"
    return "Engineering judgement required - professional review requested.", [], False, "CORRECTION_UNAVAILABLE"


def make_error(category, severity, components, section, discipline, description, measured, required, standard, suggestion, state, alts=None, key=""):
    diff = None if measured is None or required is None else round(measured - required, 4)
    return {"id": f"E{next(_ids):04d}", "category": category, "severity": severity, "components": list(components),
            "section": section, "discipline": discipline, "description": description, "measured": measured,
            "required": required, "difference": diff, "standard": standard, "suggestion": suggestion,
            "alternatives": alts or [], "state": state, "verification_state": "OPEN", "key": key}


def errors_from_results(checks, clearances, conflicts, classification, unclassified):
    errs = []
    for c in checks:
        if c.status == S.FAIL:
            sug, alts, _, st = suggest_correction("insufficient_capacity")
            if c.name in ("voltage_drop", "ampacity", "cable_sizing") and "smallest compliant size" in c.message:
                size = c.message.split("smallest compliant size:")[1].split()[0]
                sug, alts, _, st = suggest_correction("cable_size", size=size)
            errs.append(make_error(CATEGORY.get(c.discipline, "Engineering Violation"), "High", [c.component_id], c.section_id or "component-level",
                                   c.discipline, f"{c.name} failed: {c.message}", c.calculated, c.required, c.standard, sug, st, alts, key=f"check:{c.component_id}:{c.name}"))
        elif c.status == S.DATA_MISSING:
            sug, alts, _, st = suggest_correction("missing_data")
            errs.append(make_error("Missing Data", "Medium", [c.component_id], "component-level", c.discipline,
                                   f"{c.name}: {c.message}", None, None, c.standard, sug, st, key=f"missing:{c.component_id}:{c.name}"))
    for k in clearances:
        if k["status"] == S.CLEARANCE_VIOLATION:
            sug, alts, _, st = suggest_correction(S.CLEARANCE_VIOLATION, deficiency_mm=k["deficiency_mm"])
            errs.append(make_error("Clearance Violation", "Medium", [k["a"], k["b"]], k["section"], "CROSS", f"Clearance {k['measured_mm']} mm < required {k['required_mm']} mm",
                                   k["measured_mm"], k["required_mm"], f"rule source: {k['rule_source']}", sug, st, alts, key=f"pair:{k['a']}:{k['b']}"))
    for k in conflicts:
        if k["type"] == S.HARD_CLASH or k["type"] == S.ACCESS_CONFLICT or k["type"] == S.DESIGN_CONFLICT:
            structural = {"STRUCTURAL"} & set(k["disciplines"])
            sug, alts, _, st = suggest_correction(k["type"], deficiency_mm=max(0.0, (k["required_mm"] or 0) - k["measured_mm"]),
                                                  structural=bool(structural))
            errs.append(make_error("Interdisciplinary Conflict" if k["cross_discipline"] else "Clearance Violation", k["severity"],
                                   [k["a"], k["b"]], k["section"], "/".join(k["disciplines"]), f"{k['type']} between {k['a']} and {k['b']}",
                                   k["measured_mm"], k["required_mm"], f"rule source: {k['rule_source']}", sug, st, alts, key=f"pair:{k['a']}:{k['b']}"))
    for cid in unclassified:
        errs.append(make_error("Component Identification Error", "Low", [cid], "component-level", "UNCLASSIFIED",
                               "Component could not be classified with confidence", None, None, "", "Manual or AI-assisted classification requested.", "CORRECTION_UNAVAILABLE", key=f"cls:{cid}"))
    return errs
