"""SECTION 19 - engineering report generation.

HOW IT WORKS
    `build_report(result)` renders the 18 report sections of the spec as Markdown (readable by
    people and by an LLM judge) and `result_to_dict(result)` gives the same content as JSON.
    The verification summary lists every counter from spec 19.2 and the final model status
    from 19.3. Illustrative-data assumptions and PROVISIONAL verdicts are surfaced explicitly
    so nothing is presented as code-verified when it is not.
"""
from __future__ import annotations

from collections import Counter


def result_to_dict(r) -> dict:
    return {"model": r.model.name, "version": r.model.version, "units_original": r.model.units, "final_status": r.final_status,
            "summary": r.summary, "cell_mm": r.cell_mm, "classification": r.classification, "component_status": r.component_status,
            "failed_sections": r.failed_sections, "section_status": r.section_status,
            "checks": [c.__dict__ for c in r.checks], "clearances": r.clearances, "conflicts": r.conflicts, "errors": r.errors,
            "groups": r.groups, "state_history": r.state_history, "reused": r.reused}


def _table(rows, headers):
    if not rows:
        return "_none_\n"
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(str(x) for x in row) + " |" for row in rows]
    return "\n".join(out) + "\n"


def build_report(r, project: str = "", store=None, rule_set_version: str = "") -> str:
    s, L = r.summary, []
    A = L.append
    A(f"# Engineering Verification Report - {project or r.model.name}\n")
    A(f"**Final model status: `{r.final_status}`**\n")
    A("## 1. Project Information\n" + f"- Project: {project or r.model.name}\n")
    A("## 2. Model Information\n" + f"- Model: {r.model.name} (version {r.model.version}); original units: {r.model.units}; objects: {len(r.model.objects)}\n- Fingerprint: `{r.model.fingerprint()}`\n")
    A("## 3. Import and Validation Results\n" + (f"- Warnings: {r.model.warnings}\n" if r.model.warnings else "- Model validated; geometry usable.\n") +
      (f"- Invalid objects excluded: {r.model.invalid_objects}\n" if r.model.invalid_objects else ""))
    A("## 4. Segmentation Summary\n" + f"- Section size: {r.cell_mm:.0f} mm; grid {s['section_grid']}; occupied sections {s['occupied_sections']} of {s['total_sections']}.\n")
    A("## 5. Spatial Matrix Information\n" + f"- 3x3x3 scans skipped {s['empty_neighbour_checks_skipped']} empty-neighbour geometry checks (EMPTY sections are never computed).\n")
    A("## 6. Component Identification Results\n" + _table([(cid, c["type"], c["discipline"], f"{c['confidence']:.1f}", c["reason"]) for cid, c in r.classification.items()],
                                                         ["Component", "Type", "Discipline", "Confidence", "Basis"]))
    A("## 7. Connected Component Groups\n" + _table([(g, ", ".join(ids)) for g, ids in r.groups.items() if len(ids) > 1], ["Group", "Components"]))
    A("## 8. Geometric Reconstruction Results\n" + _table([(cid, len(c.sections), c.state) for cid, c in r.components.items()], ["Component", "Sections (SM)", "State"]))
    A("## 9. Clearance Analysis\n" + _table([(k["a"], k["b"], k["measured_mm"], k["required_mm"], k["status"], k["section"], k["rule_source"]) for k in r.clearances],
                                          ["A", "B", "Measured mm", "Required mm", "Status", "Section", "Rule source"]))
    for n, d in ((10, "STRUCTURAL"), (11, "CIVIL"), (12, "ELECTRICAL"), (13, "MECHANICAL")):
        rows = [(c.component_id, c.name, c.status, None if c.calculated is None else round(c.calculated, 3), None if c.required is None else round(c.required, 3),
                 c.unit, c.section_id, c.standard) for c in r.checks if c.discipline == d]
        A(f"## {n}. {d.title()} Engineering Analysis\n" + _table(rows, ["Component", "Check", "Status", "Calculated", "Required", "Unit", "Section", "Method/standard"]))
    other = [c for c in r.checks if c.discipline not in ("STRUCTURAL", "CIVIL", "ELECTRICAL", "MECHANICAL")]
    if other:
        A("### Machine design / other\n" + _table([(c.component_id, c.name, c.status, c.calculated, c.required, c.unit) for c in other], ["Component", "Check", "Status", "Calc", "Req", "Unit"]))
    A("## 14. Interdisciplinary Clash Detection\n" + _table([(k["a"], k["b"], k["type"], k["severity"], "/".join(k["disciplines"]), k["section"]) for k in r.conflicts],
                                                          ["A", "B", "Type", "Priority", "Disciplines", "Section"]))
    cats = Counter(e["category"] for e in r.errors)
    A("## 15. Error Classification\n" + _table(sorted(cats.items()), ["Category", "Count"]))
    A("## 16. Correction Recommendations\n" + _table([(e["id"], e["severity"], ",".join(e["components"]), e["section"], e["suggestion"]) for e in r.errors],
                                                    ["Error", "Severity", "Components", "Section", "Recommendation"]))
    rv = r.reused.get("revalidation")
    A("## 17. Revalidation Results\n" + (f"- Resolved: {rv['resolved']}\n- Unresolved: {rv['unresolved']}\n- New conflicts: {rv['new_conflicts']}\n" if rv else "- No revalidation performed yet.\n"))
    prov = sorted({a for c in r.checks for a in c.assumptions})
    A("## 18. Final Verification Summary\n" + _table(sorted((k.replace("_", " "), v) for k, v in s.items() if k != "section_grid"), ["Metric", "Value"]) +
      f"\n**Model status: `{r.final_status}`**\n\n" + ("### Assumptions / illustrative data in use (must be confirmed)\n" + "\n".join(f"- {a}" for a in prov) + "\n" if prov else ""))
    incomplete = [c for c in r.checks if c.status in ("INCOMPLETE", "ERROR")]
    review = [c for c in r.checks if c.status in ("REVIEW_REQUIRED", "WARNING")]
    A("## 19. Missing-Input, Incomplete and Review-Required Checks (plan 18)\n" +
      _table([(c.component_id, c.name, c.status, "; ".join(c.missing) or c.message[:90]) for c in incomplete], ["Component", "Check", "State", "Missing / reason"]) +
      "\n" + _table([(c.component_id, c.name, c.status, "; ".join(c.assumptions)[:120] or c.message[:90]) for c in review], ["Component", "Check", "State", "Assumption / concern"]))
    used = sorted({(c.rule_id, c.rule_version, c.rule_status) for c in r.checks if c.rule_id} | {(k["rule_id"], k["rule_version"], k["rule_status"]) for k in r.clearances if k.get("rule_id")})
    A("## 20. Rules Applied\n" + (f"- Rule-set version: `{rule_set_version}`\n" if rule_set_version else "") + _table(used, ["Rule", "Version", "Validation status"]))
    if store is not None:
        A("## 21. Change Proposals and Audit History\n" + _table([(c.change_id, c.revision_id, c.description, c.approval_status, c.approved_by or "-", len(c.impact_summary.get("resolved", [])), len(c.impact_summary.get("new_findings", []))) for c in store.changes.values()],
                                                                 ["Change", "Base rev", "Description", "Status", "Approved by", "Resolved", "New findings"]) + "\n" +
          _table([(e["event_id"], e["event_type"], e["user"], e["revision"]) for e in store.audit[-40:]], ["#", "Event", "User", "Revision"]))
    A("\n_Draft for engineer review: automated checks are not a stamped design. Defaults flagged above are not code values._\n")
    return "\n".join(L)
