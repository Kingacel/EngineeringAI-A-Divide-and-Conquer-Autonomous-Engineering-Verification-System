"""AI AGENT LAYER (1/4) - tool registry.

HOW IT WORKS
    Every capability of the engineering system is exposed as a `Tool` (name, description, JSON
    schema, python function). The same registry serves (a) the LLM function-calling loop and
    (b) the offline rule-based router, so behaviour is identical with or without a model.
    A `Session` holds the working state (current model, last analysis, reference data, database)
    so tools can be chained: import_model -> analyse_model -> list_errors -> apply_fix -> report.
    Tools never invent data: missing inputs come back as explicit errors/DATA_MISSING, and
    model modifications need an approver name (spec 12.4).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..analysis.engine import Engine
from ..analysis.report import build_report, result_to_dict
from ..core import states as S
from ..core.model import export_ifc, import_model
from ..corrections.revisions import ProjectStore
from ..data.database import EngineeringDB
from ..viewer import export_viewer
from . import ai_assist
from ..data.reference import ReferenceData
from ..disciplines import civil, electrical, machine_design, mechanical, structural
from . import fileio

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    fn: Callable
    def schema(self):
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}


@dataclass
class Session:
    ref: ReferenceData = field(default_factory=ReferenceData)
    model: object = None
    result: object = None
    db: EngineeringDB = field(default_factory=EngineeringDB)
    out_dir: Path = Path("agent_output")
    input_dir: Path = None
    modifications: list = field(default_factory=list)
    human_token: str = ""                 # secret known only to the human reviewer (env AEC_APPROVER_TOKEN)

    def __post_init__(self):
        self.engine = Engine(self.ref)
        self.store = ProjectStore("session", engine=self.engine)
        self.queue = ai_assist.ReviewQueue(self.store.log)
        self.human_token = self.human_token or os.environ.get("AEC_APPROVER_TOKEN", "")
        self.db.seed_standards(self.ref.standards)
        self.db.save_rules(self.engine.registry)

    def sync(self):
        """Point model/result at the store's current revision (after apply / rollback)."""
        if self.store.current_id:
            self.model, self.result = self.store.current.model, self.store.current.result


def _obj(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}


def build_tools(sess: Session) -> dict:
    out_dir = Path(sess.out_dir); out_dir.mkdir(parents=True, exist_ok=True)

    def t_import(path, unit=None):
        model, state, msg = import_model(path, unit)
        if state != S.READY_FOR_ANALYSIS:
            return {"state": state, "message": msg}
        sess.model, sess.result = model, None
        rev = sess.store.add_revision(model, sess.store.current_id, note=f"import {Path(path).name}")
        return {"revision_id": rev.revision_id, "state": state, "message": msg, "objects": len(model.objects), "units_original": model.units, "warnings": model.warnings}

    def t_analyse(cell_mm=None):
        if sess.model is None:
            return {"error": "No model imported. Call import_model first."}
        sess.result = sess.store.analyse(sess.store.current_id, cell_mm=cell_mm)
        sess.db.save_run(sess.result); sess.db.save_store(sess.store)
        r = sess.result
        return {"revision_id": sess.store.current_id, "rule_set_version": sess.engine.registry.rule_set_version(), "final_status": r.final_status,
                "summary": r.summary, "errors": len(r.errors), "reused": r.reused}

    def t_errors(severity=None, discipline=None, limit=25):
        if sess.result is None:
            return {"error": "No analysis yet. Call analyse_model."}
        es = [e for e in sess.result.errors if (not severity or e["severity"].lower() == severity.lower()) and (not discipline or discipline.upper() in e["discipline"])]
        return {"count": len(es), "errors": [{k: e[k] for k in ("id", "category", "severity", "components", "section", "description", "suggestion")} for e in es[:limit]]}

    def t_report(path=None):
        if sess.result is None:
            return {"error": "No analysis yet."}
        md = build_report(sess.result, store=sess.store, rule_set_version=sess.engine.registry.rule_set_version())
        p = Path(path) if path else out_dir / "engineering_report.md"
        p.write_text(md, encoding="utf-8"); (p.with_suffix(".json")).write_text(json.dumps(result_to_dict(sess.result), indent=2, default=str), encoding="utf-8")
        return {"report_path": str(p), "json_path": str(p.with_suffix(".json")), "status": sess.result.final_status}

    def t_propose(operations, description=""):
        """AI/agent proposes an edit: trial-run on a clone, impact summary returned. Nothing is applied."""
        if sess.result is None:
            return {"error": "Analyse first."}
        try:
            ch = sess.store.propose_change(operations, description, "ai-assistant")
        except (KeyError, ValueError) as e:
            return {"error": str(e)}
        sess.db.save_store(sess.store)
        return {"change_id": ch.change_id, "status": ch.approval_status, "impact": {k: ch.impact_summary[k] for k in ("resolved", "still_open", "new_findings", "affected_cells", "status_before", "status_after", "trade_offs")},
                "next": "A qualified human must approve (safety level >= 2). The agent cannot approve its own proposals."}

    def _human(token):
        return bool(sess.human_token) and token == sess.human_token

    def t_approve(change_id, user, role, approver_token=""):
        if not _human(approver_token):
            return {"error": "Approval requires the human reviewer's approver_token; the agent cannot self-approve."}
        try:
            ch = sess.store.approve(change_id, user, role)
        except (PermissionError, ValueError, KeyError) as e:
            return {"error": str(e)}
        return {"change_id": ch.change_id, "status": ch.approval_status, "approved_by": ch.approved_by}

    def t_apply(change_id):
        try:
            rev = sess.store.apply(change_id, "agent")
        except (PermissionError, KeyError) as e:
            return {"error": str(e)}
        sess.sync(); sess.db.save_run(sess.result); sess.db.save_store(sess.store)
        return {"new_revision": rev.revision_id, "final_status": rev.result.final_status, "parent": rev.parent_id}

    def t_rollback(revision_id, approver_token=""):
        if not _human(approver_token):
            return {"error": "Rollback requires the human approver_token."}
        rev = sess.store.rollback(revision_id, "human"); sess.sync()
        return {"new_revision": rev.revision_id, "final_status": rev.result.final_status}

    def t_changes():
        return [{"change_id": c.change_id, "status": c.approval_status, "description": c.description, "approved_by": c.approved_by} for c in sess.store.changes.values()]

    def t_audit(limit=30):
        return [{k: e[k] for k in ("event_id", "event_type", "user", "revision", "event_data")} for e in sess.store.audit[-int(limit):]]

    def t_scan_cell(q1, q2, q3, radius_mm=None):
        if sess.result is None:
            return {"error": "Analyse first (spatial index is built by analyse_model)."}
        return sess.result.matrix.scan_neighbourhood((int(q1), int(q2), int(q3)), radius_mm)

    def t_explain(error_id):
        if sess.result is None:
            return {"error": "Analyse first."}
        e = next((x for x in sess.result.errors if x["id"] == error_id), None)
        if e is None:
            return {"error": f"unknown error id {error_id}"}
        comps = [c for c in sess.result.checks if c.component_id in e["components"]]
        clr = [k for k in sess.result.clearances if {k["a"], k["b"]} == set(e["components"])]
        return {"error": {k: e[k] for k in ("id", "category", "severity", "section", "description", "measured", "required", "standard", "suggestion", "alternatives")},
                "evidence": {"checks": [{"name": c.name, "status": c.status, "calc": c.calculated, "req": c.required, "unit": c.unit, "assumptions": c.assumptions} for c in comps][:8],
                             "clearance_records": clr[:3]},
                "note": "Deterministic explanation from stored evidence; nothing here is AI-estimated."}

    def t_missing():
        if sess.result is None:
            return {"error": "Analyse first."}
        return [{"component": c.component_id, "check": c.name, "state": c.status, "needs": c.missing or [c.message[:100]]} for c in sess.result.checks if c.status in ("INCOMPLETE", "ERROR")]

    def t_suggest_class(suggestion):
        try:
            item = sess.queue.submit_classification(sess.model, suggestion)
        except (ai_assist.ValidationError, AttributeError) as e:
            return {"error": f"rejected: {e}"}
        return {"queue_id": item["id"], "status": item["status"], "note": "Classification is NOT applied until a person confirms it."}

    def t_submit_dim(dimension):
        try:
            item = sess.queue.submit_dimension(sess.model, dimension)
        except (ai_assist.ValidationError, AttributeError) as e:
            return {"error": f"rejected: {e}"}
        return {"queue_id": item["id"], "status": item["status"]}

    def t_confirm(queue_id, user, approver_token=""):
        if not _human(approver_token):
            return {"error": "Confirmation requires the human approver_token."}
        item = sess.queue.confirm(int(queue_id), sess.model, user)
        sess.result = None                                        # model changed -> must re-analyse
        return {"queue_id": item["id"], "status": item["status"], "note": "Model changed; run analyse_model again."}

    def t_rule_pack(path):
        n = sess.engine.load_rule_pack(path); sess.db.save_rules(sess.engine.registry)
        return {"rules_loaded": n, "rule_set_version": sess.engine.registry.rule_set_version()}

    def t_viewer(path=None):
        if sess.result is None:
            return {"error": "Analyse first."}
        return {"viewer_path": str(export_viewer(sess.result, path or out_dir / "viewer.html"))}

    def t_cables(feeders, defaults=None):
        rows = electrical.size_feeders(feeders, sess.ref, defaults)
        return {"ampacity_table_source": sess.ref.cable_source, "rows": rows, "note": "PROVISIONAL unless a project ampacity table is loaded."}

    def t_snow(ground_snow_psf, upwind_fetch_ft, windward=False, Ce=1.0, Ct=1.0, Is=1.0):
        return {"flat_roof_psf": structural.snow_flat_roof(ground_snow_psf, Ce, Ct, Is), "drift": structural.snow_drift(ground_snow_psf, upwind_fetch_ft, windward), "basis": "ASCE 7-16 ch.7 (US customary)"}

    def t_beam(w_kN_m, span_m, E_MPa, I_mm4, Fy_MPa=None, Zx_mm3=None):
        M, V, d = structural.beam_udl(w_kN_m, span_m, E_MPa, I_mm4)
        out = {"Mmax_kNm": M, "Vmax_kN": V, "deflection_mm": d, "span_over_deflection": span_m * 1000 / d if d else None}
        if Fy_MPa and Zx_mm3:
            out["phiMn_kNm"] = 0.9 * Fy_MPa * Zx_mm3 / 1e6
        return out

    def t_pipe(flow_L_s, inner_diameter_mm, length_m, roughness_mm=0.045, K_sum=0.0):
        v, dp, Re = mechanical.pipe_pressure_drop(flow_L_s / 1000, inner_diameter_mm / 1000, length_m, roughness_mm, K_sum)
        return {"velocity_m_s": v, "pressure_drop_kPa": dp / 1000, "reynolds": Re}

    def t_lcc(capex, annual_costs, years=25, discount_rate=0.06, escalation=None, replacements=None):
        return mechanical.life_cycle_cost(capex, annual_costs, years, discount_rate, escalation, [tuple(x) for x in (replacements or [])])

    def t_shaft(diameter_mm, torque_Nm, bending_moment_Nm, yield_MPa, Kf=1.0):
        vm, s, t = machine_design.shaft_von_mises(diameter_mm, bending_moment_Nm, torque_Nm, Kf)
        return {"von_mises_MPa": vm, "sigma_MPa": s, "tau_MPa": t, "safety_factor": yield_MPa / vm}

    def t_manning(diameter_mm, slope, n=0.013):
        return {"full_flow_L_s": civil.manning_full_pipe_Q(diameter_mm / 1000, slope, n) * 1000}

    def t_buffer(building_polygon, wetland_polygon, required_m):
        d = civil.polygon_distance([tuple(p) for p in building_polygon], [tuple(p) for p in wetland_polygon])
        return {"distance_m": d, "required_m": required_m, "complies": d >= required_m}

    def t_lookup(table, query=""):
        q = query.lower()
        if table == "materials":
            return {k: v for k, v in sess.ref.materials.items() if q in k.lower()}
        if table == "standards":
            return [s for s in sess.ref.standards if q in json.dumps(s).lower()]
        if table == "clearance_rules":
            return [r for r in sess.ref.clearance_rules if q in json.dumps(r).lower()]
        if table == "cable_table":
            return {"source": sess.ref.cable_source, "rows": sess.ref.cable_table}
        return {"error": "table must be materials | standards | clearance_rules | cable_table"}

    def t_overrides(path):
        sess.ref.load_overrides(path); sess.engine.ref = sess.ref; sess.db.seed_standards(sess.ref.standards)
        return {"loaded": path, "cable_source": sess.ref.cable_source}

    def t_ifc(path=None):
        if sess.model is None:
            return {"error": "No model."}
        p = export_ifc(sess.model, path or out_dir / f"{sess.model.name}.ifc")
        return {"ifc_path": str(p), "note": "Axis-aligned boxes only; validate with an IFC checker."}

    def t_sql(sql):
        if not sql.strip().lower().startswith("select"):
            return {"error": "read-only: SELECT statements only"}
        return sess.db.query(sql)[:100]

    def roots(): return [r for r in (sess.input_dir, out_dir) if r]

    def t_list(path=None):
        base = Path(path) if path else (sess.input_dir or out_dir)
        if not fileio.confined(base, roots()):
            return {"error": "path outside input/output folders"}
        return [{"path": str(p), "bytes": p.stat().st_size} for p in sorted(base.rglob("*")) if p.is_file()][:300]

    def t_read(path, page_from=0):
        if not fileio.confined(path, roots()):
            return {"error": "path outside input/output folders"}
        return fileio.read_any(path, page_from=int(page_from))

    def t_write(path, content):
        p = out_dir / path if not Path(path).is_absolute() else Path(path)
        if not fileio.confined(p, [out_dir]):
            return {"error": "can only write inside the output folder"}
        p.parent.mkdir(parents=True, exist_ok=True); p.write_text(content, encoding="utf-8")
        return {"written": str(p), "bytes": len(content)}

    def t_py(code, timeout=120):
        return fileio.run_python(code, out_dir, min(int(timeout), 600))

    def t_cad_doctor():
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "cad_agent.py"), "doctor"], capture_output=True, text=True, timeout=60)
        return {"exit_code": r.returncode, "output": r.stdout[-1500:] or r.stderr[-800:]}

    n, st = {"type": "number"}, {"type": "string"}
    tools = [
        Tool("import_model", "Import and validate a CAD model (.json/.ifc/.obj/.stl). Unknown units must be supplied via `unit`.", _obj({"path": st, "unit": st}, ["path"]), t_import),
        Tool("analyse_model", "Run the full divide-and-conquer analysis (segmentation, scanning, components, discipline checks, clashes).", _obj({"cell_mm": n}), t_analyse),
        Tool("list_errors", "List verification errors with correction suggestions.", _obj({"severity": st, "discipline": st, "limit": n}), t_errors),
        Tool("write_report", "Write the full engineering report (Markdown + JSON).", _obj({"path": st}), t_report),
        Tool("propose_change", "Propose a design edit (translate/set_properties on existing objects). Trial-runs it and returns impact; applies nothing.",
             _obj({"operations": {"type": "array", "items": {"type": "object"}}, "description": st}, ["operations"]), t_propose),
        Tool("approve_change", "HUMAN ONLY: approve a proposal (needs approver_token, role engineer/reviewer, safety level >= 2).", _obj({"change_id": st, "user": st, "role": st, "approver_token": st}, ["change_id", "user", "role"]), t_approve),
        Tool("apply_change", "Apply an APPROVED change as a new revision and re-run checks (previous revision preserved).", _obj({"change_id": st}, ["change_id"]), t_apply),
        Tool("rollback", "HUMAN ONLY: roll back to an earlier revision (creates a new revision).", _obj({"revision_id": st, "approver_token": st}, ["revision_id"]), t_rollback),
        Tool("list_changes", "List change proposals and their approval status.", _obj({}), t_changes),
        Tool("audit_log", "Show recent audit events (who did what, when).", _obj({"limit": n}), t_audit),
        Tool("scan_cell", "Select cell M[q1,q2,q3] and scan its 3x3x3 neighbourhood (wider if radius_mm needs it); returns candidate object ids only.", _obj({"q1": n, "q2": n, "q3": n, "radius_mm": n}, ["q1", "q2", "q3"]), t_scan_cell),
        Tool("explain_issue", "Explain a finding (by error id) with its measured/required values, rule and evidence.", _obj({"error_id": st}, ["error_id"]), t_explain),
        Tool("missing_inputs", "List every check that is INCOMPLETE/ERROR and the inputs needed.", _obj({}), t_missing),
        Tool("suggest_classification", "Submit an AI classification suggestion {object_id, suggested_type, confidence, evidence[], provenance}; queued for human review.", _obj({"suggestion": {"type": "object"}}, ["suggestion"]), t_suggest_class),
        Tool("submit_dimension", "Submit an extracted value {object_id,name,value,unit,provenance,confidence,evidence[]}; non-explicit provenance makes checks REVIEW_REQUIRED.", _obj({"dimension": {"type": "object"}}, ["dimension"]), t_submit_dim),
        Tool("confirm_suggestion", "HUMAN ONLY: confirm a queued AI suggestion (needs approver_token).", _obj({"queue_id": n, "user": st, "approver_token": st}, ["queue_id", "user"]), t_confirm),
        Tool("load_rule_pack", "Load a project rule pack JSON (versioned rules).", _obj({"path": st}, ["path"]), t_rule_pack),
        Tool("export_viewer", "Write the standalone 3D viewer (cell selection, 27-cell highlight, findings) as HTML.", _obj({"path": st}), t_viewer),
        Tool("size_cables", "Size LV feeders for ampacity and voltage drop (batch).", _obj({"feeders": {"type": "array", "items": {"type": "object"}}, "defaults": {"type": "object"}}, ["feeders"]), t_cables),
        Tool("snow_loads", "ASCE 7-16 flat-roof snow load and drift.", _obj({"ground_snow_psf": n, "upwind_fetch_ft": n, "windward": {"type": "boolean"}, "Ce": n, "Ct": n, "Is": n}, ["ground_snow_psf", "upwind_fetch_ft"]), t_snow),
        Tool("beam_check", "Simply-supported UDL beam moment, shear, deflection (and phiMn if Fy,Zx given).", _obj({"w_kN_m": n, "span_m": n, "E_MPa": n, "I_mm4": n, "Fy_MPa": n, "Zx_mm3": n}, ["w_kN_m", "span_m", "E_MPa", "I_mm4"]), t_beam),
        Tool("pipe_hydraulics", "Pipe velocity and Darcy-Weisbach pressure drop.", _obj({"flow_L_s": n, "inner_diameter_mm": n, "length_m": n, "roughness_mm": n, "K_sum": n}, ["flow_L_s", "inner_diameter_mm", "length_m"]), t_pipe),
        Tool("life_cycle_cost", "Present-value life-cycle cost over N years (e.g. cooling tower, 25 years).", _obj({"capex": n, "annual_costs": {"type": "object"}, "years": n, "discount_rate": n, "escalation": {"type": "object"}, "replacements": {"type": "array", "items": {"type": "array"}}}, ["capex", "annual_costs"]), t_lcc),
        Tool("shaft_check", "Shaft von Mises stress and static safety factor.", _obj({"diameter_mm": n, "torque_Nm": n, "bending_moment_Nm": n, "yield_MPa": n, "Kf": n}, ["diameter_mm", "torque_Nm", "bending_moment_Nm", "yield_MPa"]), t_shaft),
        Tool("manning_capacity", "Full-flow capacity of a circular drain.", _obj({"diameter_mm": n, "slope": n, "n": n}, ["diameter_mm", "slope"]), t_manning),
        Tool("buffer_check", "Distance between a building polygon and a wetland polygon (metres) against a required buffer.", _obj({"building_polygon": {"type": "array"}, "wetland_polygon": {"type": "array"}, "required_m": n}, ["building_polygon", "wetland_polygon", "required_m"]), t_buffer),
        Tool("lookup_reference", "Query engineering reference data: materials | standards | clearance_rules | cable_table.", _obj({"table": st, "query": st}, ["table"]), t_lookup),
        Tool("load_reference_overrides", "Load a project JSON file of standards tables (cable ampacity, clearance rules, materials).", _obj({"path": st}, ["path"]), t_overrides),
        Tool("export_ifc", "Export the current model as IFC4 (axis-aligned boxes).", _obj({"path": st}), t_ifc),
        Tool("query_database", "Read-only SELECT on the results database (Components, Errors, Analysis_Results, ...).", _obj({"sql": st}, ["sql"]), t_sql),
        Tool("list_files", "List input/output files (recursive).", _obj({"path": st}), t_list),
        Tool("read_file", "Read a txt/csv/json/PDF/XLSX/DOCX file as text (chunked; use page_from to continue).", _obj({"path": st, "page_from": n}, ["path"]), t_read),
        Tool("write_file", "Write a text deliverable into the output folder (md, csv, json, ifc text...).", _obj({"path": st, "content": st}, ["path", "content"]), t_write),
        Tool("run_python", "Run Python code (openpyxl/numpy available if installed) in the output folder; use for spreadsheets, solvers, unit-checked calculations.", _obj({"code": st, "timeout": n}, ["code"]), t_py),
        Tool("cad_backend_doctor", "Check FreeCAD/QCAD availability using the original CAD Core scripts.", _obj({}), t_cad_doctor),
    ]
    return {t.name: t for t in tools}
