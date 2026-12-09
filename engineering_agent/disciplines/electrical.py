"""SECTION 9.3 - Electrical engineering module (LV cable sizing, voltage drop, tray fill).

HOW IT WORKS
    * `size_feeder` implements the standard LV workflow: load current -> required ampacity
      (after derating) -> smallest standard size satisfying BOTH ampacity and the voltage-drop
      limit. Resistance comes from copper/aluminium resistivity corrected to operating
      temperature (physics, not a table); reactance is an input (default flagged).
      Voltage drop: 3-phase  dV = sqrt(3) * I * L * (R cos(phi) + X sin(phi));  1-phase uses 2*.
    * Ampacity values come from the cable table; unless the project supplies one the result is
      PROVISIONAL (see reference.py).
    * `size_feeders` batches many feeders (the requirements image shows 32 feeders/branch
      circuits) and returns a table ready for a spreadsheet/report.
    * Tray fill checks total cable cross-section against allowable fill of the tray section.
"""
from __future__ import annotations

import math

from ..core import states as S
from ..core.geometry import PipeShape
from ..data.reference import ALPHA_CU, RHO_AL_20C, RHO_CU_20C
from .base import CheckResult, Ctx, DisciplineModule


def conductor_resistance_ohm_per_km(mm2, material="Cu", temp_C=70.0):
    rho20 = RHO_CU_20C if material.lower().startswith("c") else RHO_AL_20C
    return rho20 * (1 + ALPHA_CU * (temp_C - 20.0)) / mm2 * 1000.0


def load_current(kW=None, amps=None, volts=400.0, phases=3, pf=0.9, eff=1.0):
    if amps is not None:
        return float(amps)
    if kW is None:
        raise ValueError("need kW or amps")
    k = math.sqrt(3) if phases == 3 else 1.0
    return kW * 1000.0 / (k * volts * pf * eff)


def voltage_drop(I, L_m, mm2, volts, phases=3, pf=0.9, material="Cu", temp_C=70.0, x_ohm_km=0.08):
    """Returns (volts dropped, percent)."""
    R = conductor_resistance_ohm_per_km(mm2, material, temp_C)
    phi = math.acos(pf)
    k = math.sqrt(3) if phases == 3 else 2.0
    dv = k * I * (L_m / 1000.0) * (R * pf + x_ohm_km * math.sin(phi))
    return dv, 100.0 * dv / volts


def size_feeder(I, L_m, volts, phases, pf, table, max_vd_pct, derate=1.0, material="Cu", temp_C=70.0, x_ohm_km=0.08):
    """Smallest table size meeting ampacity*derate >= I and voltage drop <= max. None if none fits."""
    for row in sorted(table, key=lambda r: r["mm2"]):
        if row["amp"] * derate >= I:
            dv, pct = voltage_drop(I, L_m, row["mm2"], volts, phases, pf, material, temp_C, x_ohm_km)
            if pct <= max_vd_pct:
                return {"mm2": row["mm2"], "ampacity_A": row["amp"], "derated_A": row["amp"] * derate, "vd_V": dv, "vd_pct": pct}
    return None


def size_feeders(feeders, ref, defaults=None):
    """Batch sizing. `feeders`: list of dicts (id, kW|amps, length_m, volts, phases, pf, max_vd_pct, derate)."""
    d = {"volts": 400.0, "phases": 3, "pf": 0.9, "max_vd_pct": 3.0, "derate": 1.0, "material": "Cu"}
    d.update(defaults or {})
    rows = []
    for f in feeders:
        p = {**d, **f}
        I = load_current(p.get("kW"), p.get("amps"), p["volts"], p["phases"], p["pf"], p.get("eff", 1.0))
        sel = size_feeder(I, p["length_m"], p["volts"], p["phases"], p["pf"], ref.cable_table, p["max_vd_pct"], p["derate"], p["material"])
        rows.append({"id": p.get("id"), "current_A": round(I, 2), "length_m": p["length_m"], **(sel or {"mm2": None}),
                     "status": ("REVIEW_REQUIRED" if ref.cable_source != "project" else "PASS") if sel else "NO_SIZE_FITS",
                     "ampacity_source": ref.cable_source})
    return rows


class ElectricalModule(DisciplineModule):
    discipline = "ELECTRICAL"
    types = {"cable", "feeder", "cable_tray", "conduit", "panel", "switchboard", "transformer", "earthing"}

    def analyse(self, obj, ref):
        ctx, out, D = Ctx(obj, ref), [], self.discipline
        if obj.obj_type in ("cable", "feeder"):
            if not ctx.get("load_kW") and not ctx.get("current_A"):
                return [CheckResult(obj.id, D, "load_current", S.DATA_MISSING, message="Load calculation pending: supply load_kW or current_A",
                                    missing=["load_kW|current_A"])]
            length = ctx.get("length_m") or (obj.shape.length / 1000 if isinstance(obj.shape, PipeShape) else None)
            if not length:
                return [CheckResult(obj.id, D, "cable_length", S.DATA_MISSING, message="Request cable routing information (length_m)", missing=["length_m"])]
            V = ctx.get("voltage_V", 400.0, "400 V line-to-line assumed")
            ph, pf = ctx.get("phases", 3, "three-phase assumed"), ctx.get("pf", 0.9, "power factor 0.9 assumed")
            I = load_current(ctx.get("load_kW"), ctx.get("current_A"), V, ph, pf, ctx.get("efficiency", 1.0))
            lim = ctx.get("max_vd_pct", 3.0, "3% voltage-drop limit assumed - confirm per code/project")
            derate = ctx.get("derating", 1.0, "no grouping/temperature derating assumed")
            mat, T = ctx.get("conductor", "Cu"), ctx.get("operating_temp_C", 70.0)
            size = ctx.get("size_mm2")
            if ref.cable_source != "project":
                ctx.assumptions.append("ampacity table is illustrative, not a code table")
            if size:
                row = next((r for r in ref.cable_table if r["mm2"] == size), None)
                if row is None:
                    return [ctx.data_missing("ampacity", [f"ampacity for {size} mm2"], D)]
                out.append(ctx.result("ampacity", row["amp"] * derate >= I, I, row["amp"] * derate, "A", "IEC 60364-5-52 style (table supplied)", f"{size} mm2", D))
                dv, pct = voltage_drop(I, length, size, V, ph, pf, mat, T)
                res = ctx.result("voltage_drop", pct <= lim, pct, lim, "%", "voltage-drop limit", f"{dv:.1f} V over {length:.0f} m", D)
                if not res.status == S.PASS and res.status != S.PROVISIONAL:
                    rec = size_feeder(I, length, V, ph, pf, ref.cable_table, lim, derate, mat, T)
                    res.message += f"; smallest compliant size: {rec['mm2'] if rec else 'none in table'} mm2"
                out.append(res)
            else:
                rec = size_feeder(I, length, V, ph, pf, ref.cable_table, lim, derate, mat, T)
                out.append(ctx.result("cable_sizing", rec is not None, rec["mm2"] if rec else None, None, "mm2", "ampacity + voltage drop",
                                      f"recommended {rec['mm2']} mm2 (VD {rec['vd_pct']:.2f}%)" if rec else "no table size satisfies limits", D))
        elif obj.obj_type == "cable_tray":
            miss = ctx.missing("cable_od_mm")
            if miss:
                return [CheckResult(obj.id, D, "tray_capacity", S.DATA_MISSING, message="Cable tray capacity needs cable_od_mm list", missing=miss)]
            ods = ctx.get("cable_od_mm"); size = obj.aabb().size
            w, h = ctx.get("tray_width_mm", min(size[0], size[1]) if max(size[0], size[1]) > 0 else 0), ctx.get("tray_depth_mm", size[2])
            fill = sum(math.pi * d * d / 4 for d in ods) / (w * h) if w * h else 1
            lim = ctx.get("max_fill", 0.4, "40% fill limit assumed")
            out.append(ctx.result("tray_fill", fill <= lim, fill, lim, "ratio", "tray fill", f"{len(ods)} cables", D))
        else:
            out.append(CheckResult(obj.id, D, "equipment_access", S.PASS, message="Equipment access and clearances evaluated in the clearance stage."))
        for r in out:
            r.discipline = D
        return out
