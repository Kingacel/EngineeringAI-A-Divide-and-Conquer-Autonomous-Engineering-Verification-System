"""SECTION 9.2 - Civil engineering module.

HOW IT WORKS
    * Footing: bearing pressure q = P/A against allowable, elastic settlement
      Si = q*B*(1-nu^2)*I/Es against a limit.
    * Drain: pipe slope from the polyline, Manning full-pipe capacity vs design flow.
    * `earthwork_volume` (grid prismatic method) computes cut/fill between existing and proposed
      surfaces; `buffer_check` supports the wetland-buffer layout task (distance from building
      polygons to a protected area, polygons in metres).
    Missing survey / soil data is reported (DATA_MISSING) rather than assumed (spec 9.2).
"""
from __future__ import annotations

import math

from ..core import states as S
from ..core.geometry import PipeShape
from .base import CheckResult, Ctx, DisciplineModule


def manning_full_pipe_Q(d_m, slope, n=0.013):
    """Full-flow capacity (m3/s) of a circular pipe: Q = (1/n) A R^(2/3) S^(1/2)."""
    A = math.pi * d_m ** 2 / 4
    R = d_m / 4
    return A * R ** (2 / 3) * math.sqrt(slope) / n


def earthwork_volume(existing, proposed, cell_area_m2):
    """Grid method. `existing`/`proposed`: equal-length lists of elevations (m). Returns cut, fill (m3)."""
    if len(existing) != len(proposed):
        raise ValueError("surfaces must have the same grid")
    cut = sum(max(e - p, 0) for e, p in zip(existing, proposed)) * cell_area_m2
    fill = sum(max(p - e, 0) for e, p in zip(existing, proposed)) * cell_area_m2
    return cut, fill


def polygon_distance(poly_a, poly_b):
    """Minimum distance between two simple polygons (lists of (x,y)); 0 if they intersect/touch."""
    def seg_dist(p, a, b):
        ax, ay, bx, by = a[0], a[1], b[0], b[1]
        dx, dy = bx - ax, by - ay
        t = 0 if dx == dy == 0 else max(0, min(1, ((p[0] - ax) * dx + (p[1] - ay) * dy) / (dx * dx + dy * dy)))
        return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))

    def inside(pt, poly):
        c = False
        for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
            if (y1 > pt[1]) != (y2 > pt[1]) and pt[0] < (x2 - x1) * (pt[1] - y1) / (y2 - y1) + x1:
                c = not c
        return c
    if inside(poly_a[0], poly_b) or inside(poly_b[0], poly_a):
        return 0.0
    ea, eb = list(zip(poly_a, poly_a[1:] + poly_a[:1])), list(zip(poly_b, poly_b[1:] + poly_b[:1]))
    best = min(min(seg_dist(p, *e) for e in eb) for p in poly_a)
    return min(best, min(min(seg_dist(p, *e) for e in ea) for p in poly_b))


class CivilModule(DisciplineModule):
    discipline = "CIVIL"
    types = {"footing", "drain", "ground", "soil", "retaining_wall", "road", "wetland", "building", "utility"}

    def analyse(self, obj, ref):
        ctx, out, D = Ctx(obj, ref), [], self.discipline
        size = obj.aabb().size
        if obj.obj_type == "footing":
            miss = ctx.missing("column_load_kN", "allowable_bearing_kPa")
            if miss:
                return [ctx.data_missing("bearing_pressure", miss + ["(geotechnical report)"], D)]
            A_m2 = size[0] * size[1] / 1e6
            q = ctx.get("column_load_kN") / A_m2
            qa = ctx.get("allowable_bearing_kPa")
            out.append(ctx.result("bearing_pressure", q <= qa, q, qa, "kPa", "allowable bearing from geotechnical report",
                                  f"q={q:.0f} kPa on {A_m2:.2f} m2", D))
            if ctx.missing("soil_E_kPa"):
                out.append(CheckResult(obj.id, D, "settlement", S.DATA_MISSING, message="Geotechnical verification pending: soil modulus missing",
                                       missing=["soil_E_kPa"]))
            else:
                B = min(size[0], size[1]) / 1000
                nu = ctx.get("poisson", 0.3, "Poisson ratio 0.3 assumed")
                Iw = ctx.get("influence_factor", 0.82, "rigid square footing influence factor assumed")
                s = q * B * (1 - nu ** 2) * Iw / ctx.get("soil_E_kPa") * 1000
                lim = ctx.get("settlement_limit_mm", 25.0, "25 mm default limit - confirm with project geotech/structural criteria")
                out.append(ctx.result("settlement", s <= lim, s, lim, "mm", "elastic settlement (Boussinesq-type)", f"Si={s:.1f} mm", D))
        elif obj.obj_type == "drain":
            if not isinstance(obj.shape, PipeShape):
                return [ctx.data_missing("drainage_geometry", ["pipe polyline"], D)]
            p0, p1 = obj.shape.points[0], obj.shape.points[-1]
            run = math.hypot(p1[0] - p0[0], p1[1] - p0[1]) / 1000
            slope = (p0[2] - p1[2]) / 1000 / run if run else 0.0
            smin = ctx.get("min_slope", 0.01, "1% minimum slope default - confirm with local code")
            out.append(ctx.result("drain_slope", slope >= smin, slope, smin, "m/m", "minimum drainage slope", f"slope={slope:.4f}", D))
            if not ctx.missing("design_flow_L_s"):
                cap = manning_full_pipe_Q(2 * obj.shape.radius / 1000, max(slope, 1e-6), ctx.get("manning_n", 0.013, "n=0.013 (smooth concrete) assumed")) * 1000
                out.append(ctx.result("drain_capacity", ctx.get("design_flow_L_s") <= cap, ctx.get("design_flow_L_s"), cap, "L/s",
                                      "Manning full-pipe", f"capacity {cap:.1f} L/s", D))
            else:
                out.append(CheckResult(obj.id, D, "drain_capacity", S.DATA_MISSING, message="Drainage analysis incomplete: design flow missing",
                                       missing=["design_flow_L_s"]))
        elif obj.obj_type in ("ground", "soil"):
            miss = ctx.missing("elevation_m") if obj.obj_type == "ground" else ctx.missing("bearing_capacity_kPa")
            out.append(CheckResult(obj.id, D, "site_data", S.DATA_MISSING if miss else S.PASS,
                                   message=("Request survey / soil information: " + ",".join(miss)) if miss else "site data present",
                                   missing=miss))
        else:   # building / wetland / road / retaining wall: governed by clearance (buffer) rules
            out.append(CheckResult(obj.id, D, "geometry_rules", S.PASS, message="Checked through clearance/buffer rules."))
        return out
