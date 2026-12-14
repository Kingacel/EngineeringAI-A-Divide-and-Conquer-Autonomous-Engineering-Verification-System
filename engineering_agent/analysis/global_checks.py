"""PLAN SECTIONS 8.3-8.4 and 10.4 - connected-system and global verification (the "conquer" stage).

HOW IT WORKS
    Local checks cannot prove that a whole building is right, so after all cells are analysed this
    module looks across the full model at relationships that span many cells:
      * system connectivity  - every object with a `system_id` must form ONE connected network using
                               declared `connects_to` relationships (never inferred from proximity);
                               `required_endpoints` must be reachable; no declared links -> INCOMPLETE.
      * structural load path - each column must reach a foundation (declared or a support directly
                               below); each beam must be tied to at least one support.
      * cumulative voltage drop - chains of feeders (`upstream_id`) are summed and compared with the
                               overall limit (a locally fine cable can still break the total).
      * drainage fall/outlet - overall fall along a drainage system and the presence of an outlet.
    Results use the plan's states: only explicit relationships/data produce PASS or FAIL; missing
    design intent returns INCOMPLETE; assumption-based passes return REVIEW_REQUIRED.
"""
from __future__ import annotations

import math

from ..core import states as S
from ..core.geometry import PipeShape
from ..disciplines.base import CheckResult
from ..spatial.scan import UnionFind

GLOBAL = "GLOBAL"


def _res(cid, name, status, msg, calc=None, req=None, unit="", std="", section=""):
    return CheckResult(cid, GLOBAL, name, status, calc, req, unit, std, msg, section_id=section)


def system_connectivity(model, classification):
    out, systems = [], {}
    for o in model.objects:
        sid = o.properties.get("system_id")
        if sid:
            systems.setdefault(sid, []).append(o.id)
    ids = model.by_id()
    for sid, members in sorted(systems.items()):
        uf = UnionFind()
        for m in members:
            uf.find(m)
        links = 0
        for m in members:
            for other in ids[m].connects_to:
                if other in members:
                    uf.union(m, other); links += 1
        if len(members) > 1 and links == 0:
            out.append(_res(f"system:{sid}", "system_connectivity", S.INCOMPLETE,
                            f"System {sid} has {len(members)} objects but no declared connections - design intent/relationships required (plan 10.4)"))
            continue
        parts = {}
        for m in members:
            parts.setdefault(uf.find(m), []).append(m)
        if len(parts) > 1:
            out.append(_res(f"system:{sid}", "system_connectivity", S.FAIL,
                            f"System {sid} is split into {len(parts)} disconnected parts: {sorted(map(sorted, parts.values()))}", len(parts), 1, "parts"))
        else:
            req = {e for m in members for e in ids[m].properties.get("required_endpoints", [])}
            unreachable = sorted(e for e in req if e not in members or uf.find(e) != uf.find(members[0]))
            if unreachable:
                out.append(_res(f"system:{sid}", "system_connectivity", S.FAIL, f"Required endpoint(s) not connected: {unreachable}"))
            else:
                out.append(_res(f"system:{sid}", "system_connectivity", S.PASS, f"System {sid}: all {len(members)} objects connected" + (" incl. required endpoints" if req else "")))
    return out


def load_path(model, classification, tol=25.0):
    import bisect
    out, objs = [], model.objects
    ids = model.by_id()
    stype = ("footing", "slab", "beam", "column", "wall", "shear_wall")
    supports = sorted((o for o in objs if classification[o.id]["type"] in stype), key=lambda o: o.aabb().hi[2])
    his = [o.aabb().hi[2] for o in supports]                       # sorted tops -> candidates found with bisect, not a full scan
    groups = UnionFind()
    for o in objs:
        groups.find(o.id)
        for t in o.connects_to:
            if t in ids:
                groups.union(o.id, t)
    footing_groups = {groups.find(o.id) for o in objs if classification[o.id]["type"] == "footing"}
    support_types = ("column", "wall", "shear_wall", "beam")
    tied_by = {}                                                   # reverse declared connections once
    for x in objs:
        if classification[x.id]["type"] in support_types:
            for t in x.connects_to:
                tied_by.setdefault(t, []).append(x.id)
    for o in objs:
        t = classification[o.id]["type"]
        if t == "column":
            b = o.aabb()
            lo_i, hi_i = bisect.bisect_left(his, b.lo[2] - tol), bisect.bisect_right(his, b.lo[2] + tol)
            below = []
            for s_ in supports[lo_i:hi_i]:
                if s_.id != o.id:
                    ov = s_.aabb().overlap_extents(b)
                    if ov[0] > 0 and ov[1] > 0:
                        below.append(s_)
            has_footing = groups.find(o.id) in footing_groups or any(classification[s_.id]["type"] == "footing" for s_ in below)
            if has_footing:
                out.append(_res(o.id, "load_path", S.PASS, "column bears on a modelled foundation"))
            elif below:
                out.append(_res(o.id, "load_path", S.PASS, f"column bears on {below[0].id}"))
            elif b.lo[2] <= tol:
                out.append(_res(o.id, "load_path", S.REVIEW_REQUIRED, "column base is at ground level but no foundation is modelled - confirm foundation design"))
            else:
                out.append(_res(o.id, "load_path", S.FAIL, f"column base at z={b.lo[2]:.0f} mm has no support below - load path interrupted"))
        elif t in ("beam", "joist"):
            tied = [x for x in o.connects_to if x in ids and classification[x]["type"] in support_types] + tied_by.get(o.id, [])
            if tied:
                out.append(_res(o.id, "load_path", S.PASS, f"member supported through {sorted(set(tied))}"))
            else:
                out.append(_res(o.id, "load_path", S.INCOMPLETE, "no declared supports for this beam - supports/connection assumptions required"))
    return out


def cumulative_voltage_drop(model, checks, default_limit=5.0):
    pct = {c.component_id: c.calculated for c in checks if c.name == "voltage_drop" and c.calculated is not None}
    ids = model.by_id()
    out = []
    for o in model.objects:
        up = o.properties.get("upstream_id")
        if o.id not in pct and not up:
            continue
        chain, cur, seen = [], o.id, set()
        while cur and cur not in seen:
            seen.add(cur); chain.append(cur); cur = ids[cur].properties.get("upstream_id") if cur in ids else None
        if len(chain) < 2 or o.id not in pct:
            continue
        # only report at the END of a chain (nothing downstream names this object as upstream)
        if any(x.properties.get("upstream_id") == o.id for x in model.objects):
            continue
        miss = [c for c in chain if c not in pct]
        if miss:
            out.append(_res(o.id, "cumulative_voltage_drop", S.INCOMPLETE, f"voltage drop not available for {miss}; cannot total the feeder chain"))
            continue
        total = sum(pct[c] for c in chain)
        lim = o.properties.get("max_total_vd_pct")
        status = S.PASS if total <= (lim or default_limit) else S.FAIL
        msg = f"chain {' <- '.join(chain)}: total {total:.2f}%"
        if lim is None:
            msg += f" vs assumed overall limit {default_limit}% (not supplied)"
            status = S.REVIEW_REQUIRED if status == S.PASS else status
        out.append(_res(o.id, "cumulative_voltage_drop", status, msg, total, lim or default_limit, "%", "overall voltage-drop limit"))
    return out


def drainage_system(model, default_min_slope=0.01):
    systems = {}
    for o in model.objects:
        if o.obj_type == "drain" and o.properties.get("system_id"):
            systems.setdefault(o.properties["system_id"], []).append(o)
    out = []
    for sid, drains in sorted(systems.items()):
        outlet = any(x.properties.get("is_outlet") for x in model.objects if x.properties.get("system_id") == sid)
        L = sum(d.shape.length for d in drains if isinstance(d.shape, PipeShape)) / 1000
        fall = sum((d.shape.points[0][2] - d.shape.points[-1][2]) for d in drains if isinstance(d.shape, PipeShape)) / 1000
        slope = fall / L if L else 0.0
        if not outlet:
            out.append(_res(f"system:{sid}", "drainage_outlet", S.INCOMPLETE, f"drainage system {sid}: no object flagged is_outlet - discharge connection unknown"))
        smin = drains[0].properties.get("min_overall_slope")
        status = S.PASS if slope >= (smin or default_min_slope) else S.FAIL
        if smin is None and status == S.PASS:
            status = S.REVIEW_REQUIRED
        out.append(_res(f"system:{sid}", "drainage_overall_fall", status, f"overall fall {fall:.2f} m over {L:.1f} m", slope, smin or default_min_slope, "m/m"))
    return out


def run_global_checks(model, classification, checks):
    return system_connectivity(model, classification) + load_path(model, classification) + cumulative_voltage_drop(model, checks) + drainage_system(model)
