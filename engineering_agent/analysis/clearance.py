"""SECTIONS 7 and 11 - clearance, clash and interdisciplinary conflict detection.

HOW IT WORKS
    Only candidate pairs found by the neighbourhood scan are measured (divide-and-conquer: no
    O(n^2) pass over the whole model). For each pair:
        clearance = signed_distance(shapeA, shapeB)   (+ separated, 0 touching, - overlapping)
        required  = ReferenceData.clearance_rule(typeA, typeB).min_mm
    Verdict ladder (spec 7.3): overlap -> GEOMETRIC_CLASH; clearance < required ->
    CLEARANCE_VIOLATION; rule from an `illustrative` source -> still evaluated but the record
    carries `rule_source` so reports show it must be confirmed. Pairs of objects in the SAME
    assembly (declared connected) are skipped - a beam bolted to its column is not a clash.
    Conflicts (spec 11) are the cross-discipline subset, with a rule-based priority (Critical ..
    Informational) - priority is NEVER chosen by an AI model.
    The section responsible is the one containing the contact/overlap centre point.
"""
from __future__ import annotations

from ..core import states as S
from ..core.geometry import overlap_volume, signed_distance
from ..data.reference import ACCESS_ENVELOPE_TYPES

CRITICAL_TYPES = {"column", "beam", "footing", "shear_wall", "transformer", "panel"}


def pair_location(a, b):
    """Centre of the overlap (or midpoint of closest bounding boxes) as an xyz point."""
    A, B = a.aabb(), b.aabb()
    lo = tuple(max(x, y) for x, y in zip(A.lo, B.lo)); hi = tuple(min(x, y) for x, y in zip(A.hi, B.hi))
    if all(h >= l for l, h in zip(lo, hi)):
        return tuple((l + h) / 2 for l, h in zip(lo, hi))
    return tuple((x + y) / 2 for x, y in zip(A.center, B.center))


def severity(kind, type_a, type_b, deficiency_mm):
    """Rule-based priority table (spec 11.4)."""
    structural = bool({type_a, type_b} & CRITICAL_TYPES)
    if kind == S.HARD_CLASH:
        return "Critical" if structural else "High"
    if kind == S.ACCESS_CONFLICT:
        return "Medium"
    if kind == S.CLEARANCE_CONFLICT:
        return "High" if deficiency_mm > 100 and structural else "Medium" if deficiency_mm > 25 else "Low"
    return "Informational"


def evaluate_pairs(model, matrix, scan, classification, registry, previous=None, changed=frozenset()):
    """Return (clearances, conflicts). Each is a list of dicts (see database.py columns)."""
    objs, clearances, conflicts = model.by_id(), [], []
    group_of = {c.object_id: c.group_id for c in scan.components.values()}
    # Incremental reuse (plan 19.2): a pair record is reusable only if neither object changed AND the grid is identical
    # (same origin + cell size -> same section labels). Anything else is recomputed.
    reuse = {}
    if previous is not None and previous.matrix.origin == matrix.origin and previous.matrix.cell == matrix.cell:
        for k in previous.clearances:
            if k["a"] not in changed and k["b"] not in changed:
                reuse[(k["a"], k["b"])] = k
    reused_conflicts = {}
    if reuse:
        for c in previous.conflicts:
            reused_conflicts[(c["a"], c["b"])] = c
    for pair in sorted(tuple(sorted(p)) for p in scan.candidate_pairs):
        ida, idb = pair
        a, b = objs[ida], objs[idb]
        if group_of.get(ida) == group_of.get(idb):          # declared connected assembly - not a clash
            continue
        if (ida, idb) in reuse:
            clearances.append(reuse[(ida, idb)])
            if (ida, idb) in reused_conflicts:
                conflicts.append(reused_conflicts[(ida, idb)])
            continue
        ta, tb = classification[ida]["type"], classification[idb]["type"]
        rule = registry.clearance_rule(ta, tb)             # versioned Rule (plan 11), not a bare number
        required = float(rule.thresholds["min_mm"]) if rule else None
        rkind = rule.thresholds.get("kind", "") if rule else None
        rsource = ("illustrative" if rule.validation_status == "draft" else "project") if rule else None
        approved = idb in a.properties.get("approved_intersections", []) or ida in b.properties.get("approved_intersections", [])
        # BROAD PHASE (plan 5.4): bounding boxes bound the true distance from below (pipe boxes include the radius), so a
        # pair whose boxes are already >= the required clearance apart cannot violate the rule - skip the exact test.
        gap = a.aabb().distance(b.aabb())
        broad_clear = required is not None and gap >= required and not (a.aabb().signed_distance(b.aabb()) < 0)
        measured = gap if broad_clear else signed_distance(a.shape, b.shape)
        loc = pair_location(a, b)
        sec = "M<%d,%d,%d>" % matrix.index_of(loc)
        approx = bool(getattr(a.shape, "approximate", False) or getattr(b.shape, "approximate", False))
        if required is None:
            status = S.CLEARANCE_STANDARD_MISSING
        elif measured < 0 and approved:
            status = S.INTENTIONAL_INTERSECTION            # plan 10.1: designed penetration is recorded, not flagged
        elif measured < 0:
            status = S.GEOMETRIC_CLASH
        elif measured < required:
            status = S.CLEARANCE_VIOLATION
        else:
            status = S.CLEARANCE_VALID
        rec = {"a": ida, "b": idb, "measured_mm": round(measured, 3), "required_mm": required, "status": status,
               "section": sec, "location": [round(v, 1) for v in loc], "rule_source": rsource, "rule_kind": rkind,
               "rule_id": rule.rule_id if rule else None, "rule_version": rule.version if rule else None,
               "rule_status": rule.validation_status if rule else None, "rule_citation": rule.citation() if rule else None, "approximate_geometry": approx, "measured_exact": not broad_clear,
               "overlap_volume_mm3": round(overlap_volume(a.shape, b.shape), 1) if measured < 0 else 0.0,
               "deficiency_mm": round((required - measured), 3) if required is not None and measured < required else 0.0}
        clearances.append(rec)
        if status in (S.CLEARANCE_VALID, S.CLEARANCE_STANDARD_MISSING, S.INTENTIONAL_INTERSECTION):
            continue
        da, db = classification[ida]["discipline"], classification[idb]["discipline"]
        if status == S.GEOMETRIC_CLASH:
            ctype = S.HARD_CLASH
        elif rkind == "maintenance":
            ctype = S.ACCESS_CONFLICT
        elif rkind == "regulatory_buffer":
            ctype = S.DESIGN_CONFLICT
        else:
            ctype = S.CLEARANCE_CONFLICT
        conflicts.append({"a": ida, "b": idb, "type": ctype, "cross_discipline": da != db, "disciplines": [da, db],
                          "severity": severity(ctype, ta, tb, rec["deficiency_mm"]), "section": sec, "location": rec["location"],
                          "measured_mm": rec["measured_mm"], "required_mm": required, "rule_source": rec["rule_source"], "rule_id": rec["rule_id"]})
    return clearances, conflicts
