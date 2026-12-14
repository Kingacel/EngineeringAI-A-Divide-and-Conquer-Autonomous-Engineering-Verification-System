"""Additional discipline requested by the user: Machine Design and Engineering.

HOW IT WORKS (Shigley-style textbook methods)
    * Shaft: bending sigma = 32M/(pi d^3), torsion tau = 16T/(pi d^3), von Mises
      sigma' = sqrt(sigma^2 + 3 tau^2) with stress-concentration factor Kf; safety factor n = Sy/sigma'.
    * Bearing: basic rating life L10 = (C/P)^p million revolutions (p=3 ball, 10/3 roller),
      hours = L10*1e6/(60*rpm).
    * Bolt: axial stress F/At compared with proof strength divided by the required factor.
    Safety-factor targets default to illustrative values and are flagged as assumptions.
"""
from __future__ import annotations

import math

from ..core import states as S
from .base import CheckResult, Ctx, DisciplineModule


def shaft_von_mises(d_mm, M_Nm, T_Nm, Kf=1.0):
    d = d_mm / 1000
    sigma = Kf * 32 * M_Nm / (math.pi * d ** 3) / 1e6      # MPa
    tau = 16 * T_Nm / (math.pi * d ** 3) / 1e6
    return math.sqrt(sigma ** 2 + 3 * tau ** 2), sigma, tau


def bearing_life_hours(C_kN, P_kN, rpm, roller=False):
    p = 10 / 3 if roller else 3.0
    L10 = (C_kN / P_kN) ** p
    return L10 * 1e6 / (60 * rpm), L10


class MachineDesignModule(DisciplineModule):
    discipline = "MACHINE_DESIGN"
    types = {"shaft", "bearing", "gear", "bolt", "spring", "fastener"}

    def analyse(self, obj, ref):
        ctx, out, D = Ctx(obj, ref), [], self.discipline
        if obj.obj_type == "shaft":
            miss = ctx.missing("torque_Nm", "bending_moment_Nm")
            mat = ref.material(obj.material or "")
            if miss or not mat:
                return [ctx.data_missing("shaft_stress", miss + ([] if mat else ["material"]), D)]
            d = ctx.get("diameter_mm", min(obj.aabb().size[:2]) if obj.aabb().size[0] != obj.aabb().size[2] else obj.aabb().size[0], "diameter from bounding box")
            vm, s, t = shaft_von_mises(d, ctx.get("bending_moment_Nm"), ctx.get("torque_Nm"), ctx.get("Kf", 1.0, "stress concentration Kf=1 assumed"))
            n = mat["Fy_MPa"] / vm
            req = ctx.get("required_safety_factor", 2.0, "static safety factor 2.0 assumed")
            out.append(ctx.result("shaft_static_safety", n >= req, n, req, "-", "distortion-energy static yield", f"sigma'={vm:.1f} MPa", D))
        elif obj.obj_type == "bearing":
            miss = ctx.missing("dynamic_rating_kN", "equivalent_load_kN", "speed_rpm")
            if miss:
                return [ctx.data_missing("bearing_life", miss, D)]
            h, L10 = bearing_life_hours(ctx.get("dynamic_rating_kN"), ctx.get("equivalent_load_kN"), ctx.get("speed_rpm"), ctx.get("roller", False))
            req = ctx.get("required_life_h", 20000.0, "20,000 h design life assumed")
            out.append(ctx.result("bearing_L10", h >= req, h, req, "h", "ISO 281 basic rating life", f"L10={L10:.1f} Mrev", D))
        elif obj.obj_type in ("bolt", "fastener"):
            miss = ctx.missing("axial_force_kN", "tensile_area_mm2", "proof_strength_MPa")
            if miss:
                return [ctx.data_missing("bolt_tension", miss, D)]
            stress = ctx.get("axial_force_kN") * 1000 / ctx.get("tensile_area_mm2")
            allow = ctx.get("proof_strength_MPa") / ctx.get("required_safety_factor", 1.5, "safety factor 1.5 assumed")
            out.append(ctx.result("bolt_tension", stress <= allow, stress, allow, "MPa", "proof-strength criterion", "", D))
        else:
            out.append(CheckResult(obj.id, D, "machine_element", S.DATA_MISSING, message=f"No method for {obj.obj_type}; manual review.", missing=["method"]))
        for r in out:
            r.discipline = D
        return out
