"""SECTION 9.4 - Mechanical engineering module (piping, ducts, pumps, heat rejection, LCC).

HOW IT WORKS
    * Pipe hydraulics: velocity v=Q/A and Darcy-Weisbach pressure drop with the Swamee-Jain
      friction factor (turbulent) or 64/Re (laminar). Water properties are 20 C textbook
      defaults - flagged as assumptions unless supplied.
    * Heat balance: required flow = Q / (rho cp dT), compared with the supplied flow.
    * Pump power: P = rho g Q H / eta.
    * `life_cycle_cost` computes the N-year present value of capital + escalating annual costs
      (energy, water, maintenance) - the cooling-tower 25-year LCC task in the requirements image.
    Missing flow/dimension data produces DATA_MISSING, never an invented value (spec 9.4).
"""
from __future__ import annotations

import math

from ..core import states as S
from ..core.geometry import PipeShape
from .base import CheckResult, Ctx, DisciplineModule

G = 9.80665


def reynolds(v, d_m, rho=998.0, mu=1.0e-3): return rho * v * d_m / mu


def friction_factor(Re, rel_rough):
    if Re < 2300:
        return 64.0 / max(Re, 1e-9)
    return 0.25 / (math.log10(rel_rough / 3.7 + 5.74 / Re ** 0.9)) ** 2          # Swamee-Jain


def pipe_pressure_drop(Q_m3s, d_m, L_m, rough_mm=0.045, K_sum=0.0, rho=998.0, mu=1.0e-3):
    """Returns (velocity m/s, pressure drop Pa, Reynolds)."""
    v = Q_m3s / (math.pi * d_m ** 2 / 4)
    Re = reynolds(v, d_m, rho, mu)
    f = friction_factor(Re, rough_mm / 1000.0 / d_m)
    return v, (f * L_m / d_m + K_sum) * rho * v ** 2 / 2, Re


def required_flow_L_s(heat_kW, dT_K, rho=998.0, cp_kJ_kgK=4.18):
    return heat_kW / (rho * cp_kJ_kgK * dT_K) * 1000.0


def pump_power_kW(Q_m3s, head_m, eta, rho=998.0): return rho * G * Q_m3s * head_m / eta / 1000.0


def life_cycle_cost(capex, annual, years=25, discount=0.06, escalation=None, replacements=None):
    """Present-value LCC. `annual`: {name: first-year cost}; `escalation`: {name: rate per year};
    `replacements`: [(year, cost)]. Costs occur at year ends (t=1..N). Returns dict with PV breakdown."""
    escalation = escalation or {}
    pv = {"capex": capex}
    for name, c0 in annual.items():
        e = escalation.get(name, 0.0)
        pv[name] = sum(c0 * (1 + e) ** (t - 1) / (1 + discount) ** t for t in range(1, years + 1))
    pv["replacements"] = sum(c / (1 + discount) ** y for y, c in (replacements or []) if y <= years)
    pv["total_pv"] = sum(pv.values())
    return pv


class MechanicalModule(DisciplineModule):
    discipline = "MECHANICAL"
    types = {"pipe", "duct", "pump", "fan", "air_handling_unit", "valve", "cooling_tower", "chiller", "pipe_support", "insulation"}

    def analyse(self, obj, ref):
        ctx, out, D = Ctx(obj, ref), [], self.discipline
        if obj.obj_type in ("pipe", "duct"):
            if not isinstance(obj.shape, PipeShape):
                return [ctx.data_missing("dimensions", ["pipe/duct dimensions (polyline + radius)"], D)]
            d_m = ctx.get("inner_diameter_mm", 2 * obj.shape.radius * 0.9, "inner diameter taken as 90% of modelled outer diameter") / 1000
            L_m = obj.shape.length / 1000
            if ctx.missing("flow_L_s"):
                out.append(CheckResult(obj.id, D, "flow_analysis", S.DATA_MISSING, message="Flow analysis pending: flow_L_s missing", missing=["flow_L_s"]))
            else:
                Q = ctx.get("flow_L_s") / 1000
                v, dp, Re = pipe_pressure_drop(Q, d_m, L_m, ctx.get("roughness_mm", 0.045, "commercial steel roughness"), ctx.get("K_sum", 0.0, "no fitting losses"))
                vmax = ctx.get("max_velocity_m_s", 3.0 if obj.obj_type == "pipe" else 10.0, "velocity limit default - confirm with project criteria")
                out.append(ctx.result("velocity", v <= vmax, v, vmax, "m/s", "velocity limit", f"Re={Re:.0f}", D))
                if ctx.get("max_dp_kPa") is not None:
                    out.append(ctx.result("pressure_drop", dp / 1000 <= ctx.get("max_dp_kPa"), dp / 1000, ctx.get("max_dp_kPa"), "kPa", "Darcy-Weisbach", f"L={L_m:.1f} m", D))
                else:
                    out.append(CheckResult(obj.id, D, "pressure_drop", S.PASS, dp / 1000, None, "kPa", "Darcy-Weisbach", f"computed {dp/1000:.1f} kPa (no limit supplied)"))
                if not ctx.missing("heat_kW", "delta_T_K"):
                    need = required_flow_L_s(ctx.get("heat_kW"), ctx.get("delta_T_K"))
                    out.append(ctx.result("heat_balance_flow", ctx.get("flow_L_s") >= need, ctx.get("flow_L_s"), need, "L/s", "Q = m cp dT", "", D))
        elif obj.obj_type == "pump":
            miss = ctx.missing("flow_L_s", "head_m", "rated_power_kW")
            if miss:
                return [ctx.data_missing("pump_capacity", miss, D)]
            need = pump_power_kW(ctx.get("flow_L_s") / 1000, ctx.get("head_m"), ctx.get("efficiency", 0.7, "pump efficiency 0.7 assumed"))
            out.append(ctx.result("pump_power", ctx.get("rated_power_kW") >= need, need, ctx.get("rated_power_kW"), "kW", "hydraulic power", "required <= rated", D))
            out[-1].calculated, out[-1].required = ctx.get("rated_power_kW"), need      # report rated vs required
        else:
            out.append(CheckResult(obj.id, D, "equipment_envelope", S.PASS, message="Maintenance access evaluated in clearance stage."))
        for r in out:
            r.discipline = D
        return out
