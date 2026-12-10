"""SECTION 9.1 - Structural engineering module.

HOW IT WORKS
    * `load_combinations` applies ASCE 7-16 LRFD basic combinations (subset) to D, L, S.
    * Beams: factored moment/shear (simply supported UDL, full lateral support assumed - stated
      in the message), service deflection against L/limit.
    * Columns: AISC 360 Ch. E3 flexural-buckling compression strength phi*Pn.
    * Snow: ASCE 7-16 flat-roof snow load and leeward/windward drift height (US customary
      formulas, wrapped to SI) - needed for the roof-deck task in the requirements image.
    Section properties come from metadata; if absent they are DERIVED from the bounding box as
    a solid rectangle and flagged as an assumption (so the result is PROVISIONAL, not PASS).
    Loads are never invented: no loads -> LOAD_DATA_MISSING (spec 9.1 conditions).
"""
from __future__ import annotations

import math

from ..core import states as S
from .base import CheckResult, Ctx, DisciplineModule

PHI_B = 0.9      # AISC flexure resistance factor
PHI_C = 0.9      # AISC compression resistance factor


# ---------------------------------------------------------------- pure calculations
def load_combinations(D=0.0, L=0.0, S_=0.0):
    """ASCE 7-16 2.3.1 LRFD combos without wind/seismic. Returns (governing_value, name, all)."""
    combos = {"1.4D": 1.4 * D, "1.2D+1.6L+0.5S": 1.2 * D + 1.6 * L + 0.5 * S_, "1.2D+1.6S+L": 1.2 * D + 1.6 * S_ + L}
    name = max(combos, key=combos.get)
    return combos[name], name, combos


def snow_flat_roof(pg, Ce=1.0, Ct=1.0, Is=1.0):
    """ASCE 7-16 Eq. 7.3-1: pf = 0.7 Ce Ct Is pg (any consistent pressure unit)."""
    return 0.7 * Ce * Ct * Is * pg


def snow_drift(pg_psf, lu_ft, windward=False):
    """ASCE 7-16 7.7 drift. Inputs: ground snow load (psf) and upwind fetch lu (ft).
    Returns dict(hd_ft, gamma_pcf, pd_psf, width_ft). Leeward hd = 0.43 lu^(1/3)(pg+10)^(1/4) - 1.5;
    windward drift is 0.75 of that formula."""
    gamma = min(0.13 * pg_psf + 14.0, 30.0)
    hd = 0.43 * lu_ft ** (1 / 3) * (pg_psf + 10.0) ** 0.25 - 1.5
    hd = max(hd, 0.0) * (0.75 if windward else 1.0)
    return {"hd_ft": hd, "gamma_pcf": gamma, "pd_psf": gamma * hd, "width_ft": 4.0 * hd}


def beam_udl(w_kN_m, L_m, E_MPa, I_mm4):
    """Simply supported beam under UDL. Returns Mmax (kN.m), Vmax (kN), deflection (mm)."""
    M = w_kN_m * L_m ** 2 / 8
    V = w_kN_m * L_m / 2
    delta = 5 * w_kN_m * (L_m * 1000) ** 4 / (384 * E_MPa * I_mm4)   # w in kN/m == N/mm -> result in mm
    return M, V, delta


def column_phi_pn(Fy, E, Ag, r, KL):
    """AISC 360-16 E3. Units: MPa, mm, mm2 -> kN."""
    slender = KL / r
    Fe = math.pi ** 2 * E / slender ** 2
    Fcr = (0.658 ** (Fy / Fe)) * Fy if slender <= 4.71 * math.sqrt(E / Fy) else 0.877 * Fe
    return PHI_C * Fcr * Ag / 1000.0, Fcr, slender


class StructuralModule(DisciplineModule):
    discipline = "STRUCTURAL"
    types = {"beam", "joist", "roof_deck", "column", "slab", "brace", "wall", "shear_wall"}

    def _section(self, ctx, size):
        """Section properties from metadata, else solid-rectangle estimate from the bounding box."""
        p = ctx.obj.properties
        if p.get("Ix_mm4") and p.get("Zx_mm3"):
            return p["Ix_mm4"], p["Zx_mm3"], p.get("Aw_mm2", p.get("A_mm2")), p.get("A_mm2")
        w, d = (size[1], size[2]) if ctx.obj.obj_type != "column" else (size[0], size[1])
        ctx.assumptions.append(f"section properties derived from bounding box as solid {w:.0f}x{d:.0f} mm rectangle")
        return w * d ** 3 / 12, w * d ** 2 / 4, w * d, w * d   # Ix, plastic Z (b d^2/4), Aw, A

    def analyse(self, obj, ref):
        ctx, out = Ctx(obj, ref), []
        D = self.discipline
        mat = ref.material(obj.material or "") if obj.material else None
        size = obj.aabb().size
        if obj.obj_type in ("beam", "joist", "roof_deck"):
            need = ctx.missing("w_dead_kN_m")
            if not obj.material or mat is None:
                return [ctx.data_missing("material", ["material (known name)"], D)]
            if need:
                return [CheckResult(obj.id, D, "load_data", S.DATA_MISSING, message="LOAD_DATA_MISSING: supply w_dead_kN_m "
                        "(and w_live_kN_m / w_snow_kN_m as applicable)", missing=need, standard="ASCE 7-16")]
            L_m = ctx.get("span_mm", max(size[0], size[1]), "span taken as longest plan dimension of the bounding box") / 1000
            Ix, Zx, Aw, _A = self._section(ctx, size)
            wD, wL, wS = ctx.get("w_dead_kN_m", 0.0), ctx.get("w_live_kN_m", 0.0), ctx.get("w_snow_kN_m", 0.0)
            wu, combo, _ = load_combinations(wD, wL, wS)
            Mu, Vu, _ = beam_udl(wu, L_m, mat["E_MPa"], Ix)
            phiMn = PHI_B * mat["Fy_MPa"] * Zx / 1e6
            out.append(ctx.result("bending", Mu <= phiMn, Mu, phiMn, "kN.m", "AISC 360-16 Ch.F (full lateral support assumed)",
                                  f"Mu={Mu:.1f} vs phiMn={phiMn:.1f} (governing combo {combo})", D))
            phiVn = 0.9 * 0.6 * mat["Fy_MPa"] * Aw / 1000
            out.append(ctx.result("shear", Vu <= phiVn, Vu, phiVn, "kN", "AISC 360-16 Ch.G", f"Vu={Vu:.1f} vs phiVn={phiVn:.1f}", D))
            ratio = ctx.get("deflection_limit_ratio", 360, "default serviceability limit L/360 - confirm with project criteria")
            _, _, delta = beam_udl(wD + wL + wS, L_m, mat["E_MPa"], Ix)
            allow = L_m * 1000 / ratio
            out.append(ctx.result("deflection", delta <= allow, delta, allow, "mm", f"L/{ratio}", f"service deflection {delta:.1f} mm", D))
        elif obj.obj_type == "column":
            if ctx.missing("axial_load_kN") or not mat:
                return [ctx.data_missing("axial_compression", ctx.missing("axial_load_kN") + ([] if mat else ["material"]), D, "AISC 360-16 Ch.E")]
            Ix, _Z, _Aw, A = self._section(ctx, size)
            Lc = ctx.get("height_mm", size[2])
            K = ctx.get("K_factor", 1.0, "K=1.0 pinned-pinned assumed")
            r = ctx.get("r_mm", math.sqrt((min(size[0], size[1]) ** 4 / 12) / (size[0] * size[1])) if A else None,
                        "radius of gyration from rectangular bounding box")
            phiPn, Fcr, sl = column_phi_pn(mat["Fy_MPa"], mat["E_MPa"], A, r, K * Lc)
            Pu = ctx.get("axial_load_kN")
            res = ctx.result("buckling", Pu <= phiPn, Pu, phiPn, "kN", "AISC 360-16 E3", f"KL/r={sl:.0f}, Fcr={Fcr:.0f} MPa", D)
            if sl > 200:
                res.status, res.message = S.FAIL, res.message + "; KL/r exceeds 200 recommended limit"
            out.append(res)
        else:
            out.append(CheckResult(obj.id, D, "member_check", S.DATA_MISSING, standard="",
                                   message=f"No calculation method implemented for {obj.obj_type}; manual review required.",
                                   missing=["calculation method"]))
        for r in out:
            r.discipline = D
        return out
