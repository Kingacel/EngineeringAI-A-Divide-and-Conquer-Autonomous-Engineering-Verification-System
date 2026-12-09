"""Task planning: decide WHAT the task is before choosing tools (no forced CAD pipeline).

HOW IT WORKS
    `plan_task(prompt, files, outputs)` extracts, with deterministic rules (no model call): discipline scores, requested
    deliverables (explicit output specs + file names mentioned after "write/save/deliver/output"), input files, units,
    cited standards, quantitative constraints and acceptance criteria. It also picks a pipeline:
      * "cad3d"        - CAD/IFC input AND an intent that needs geometry (clash, clearance, coordination, 3D model);
      * "ifc_generate" - an .ifc deliverable is requested (model must be produced and clash-checked);
      * "calc_report"  - everything else (calculations, spreadsheets, memos, drawings review).
        Nothing here invents information: unknown fields stay empty and are reported.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath

DISCIPLINES = {
    "STRUCTURAL": ["structural", "beam", "column", "joist", "roof deck", "snow", "drift", "seismic", "shear wall", "diaphragm", "footing", "load combination", "steel deck", "asce 7", "aisc"],
    "CIVIL": ["civil", "site", "grading", "wetland", "drainage", "storm", "soil", "geotech", "settlement", "earthwork", "utility route", "road", "boring"],
    "ELECTRICAL": ["electrical", "cable", "feeder", "voltage drop", "switchboard", "panel", "breaker", "ampacity", "branch circuit", "conduit", "transformer", "lv ", "nec", "iec 60364"],
    "MECHANICAL": ["mechanical", "hvac", "duct", "chilled", "pipe", "pump", "cooling tower", "heat rejection", "life-cycle", "life cycle", "lcc", "ashrae", "boiler", "chiller", "fan"],
    "MACHINE_DESIGN": ["shaft", "bearing", "gear", "bolt", "fastener", "machine design", "torque", "fatigue"],
}
EXT_FORMATS = {".pdf": "pdf", ".docx": "docx", ".doc": "docx", ".xlsx": "xlsx", ".xlsm": "xlsx", ".csv": "csv", ".json": "json", ".dxf": "dxf", ".dwg": "dwg",
               ".step": "step", ".stp": "step", ".ifc": "ifc", ".md": "md", ".txt": "txt", ".png": "png", ".jpg": "jpg", ".jpeg": "jpg", ".yaml": "yaml", ".yml": "yaml", ".py": "py"}
CAD_EXT = {".ifc", ".dxf", ".dwg", ".step", ".stp", ".obj", ".stl", ".json"}
GEOM_INTENT = re.compile(r"\b(clash|clearance|collision|coordinat|3d|spatial|bim|interfer|route .* around|intersect)", re.I)
STANDARDS = re.compile(r"\b(ASCE\s*7(?:-\d+)?|AISC\s*\d+(?:-\d+)?|ACI\s*318(?:-\d+)?|IBC(?:\s*\d{4})?|NEC|NFPA\s*\d+[A-Z]?|IEC\s*\d{4,5}(?:-\d+)*|BS\s*7671|ASHRAE\s*\d+(?:\.\d+)?|ASME\s*[A-Z]\d+(?:\.\d+)?|EN\s*199\d(?:-\d+)*|Eurocode\s*\d|IEEE\s*\d+|NBC|CSA\s*[A-Z]\d+)\b", re.I)
UNITS = re.compile(r"(?<![A-Za-z])(mm|cm|m|km|in|ft|kN|N|kPa|MPa|psf|psi|ksi|kW|kVA|A|V|L/s|m3/h|gpm|°C|K|kg|lb|%)(?![A-Za-z])")
CONSTRAINT = re.compile(r"[^.\n]*\b(must|shall|should not|not exceed|at least|at most|no more than|no less than|maximum|minimum|limit|within|required)\b[^.\n]*[.\n]?", re.I)
EXTS = r"(?:pdf|docx?|xlsx?m?|csv|json|dxf|dwg|stp|step|ifc|md|txt|obj|stl|png|jpe?g|ya?ml|py)"
# a path is either quoted (may contain spaces) or an unquoted run of path characters (no spaces)
FILE_REF = re.compile(r"[\"'`]([^\"'`\n]+?\." + EXTS + r")[\"'`]|(?<![\w/.~-])((?:\.{0,2}/)?[\w~][\w./~-]*\." + EXTS + r")(?![\w])", re.I)
OUT_CTX = re.compile(r"(write|save|deliver|output|produce|create|export|generate|submit|provide|put|place|store|return|prepare|draft|compile|make|emit|dump)[^\n]{0,120}$", re.I)


@dataclass
class TaskPlan:
    discipline: str = "UNKNOWN"
    discipline_scores: dict = field(default_factory=dict)
    pipeline: str = "calc_report"
    deliverables: list = field(default_factory=list)        # [{"path","format","explicit"}]
    input_files: list = field(default_factory=list)
    units_mentioned: list = field(default_factory=list)
    standards: list = field(default_factory=list)
    constraints: list = field(default_factory=list)
    acceptance_criteria: list = field(default_factory=list)
    unknowns: list = field(default_factory=list)

    def to_dict(self): return asdict(self)


def fmt_of(path: str) -> str:
    return EXT_FORMATS.get(PurePosixPath(path.lower()).suffix, "")


def plan_task(prompt: str, files=(), outputs=()) -> TaskPlan:
    text = prompt.lower()
    names = " ".join(str(f).lower() for f in files)
    scores = {d: sum(text.count(k) for k in kws) + sum(names.count(k.strip()) for k in kws) for d, kws in DISCIPLINES.items()}
    best = max(scores, key=scores.get)
    plan = TaskPlan(discipline=best if scores[best] else "UNKNOWN", discipline_scores=scores)
    # deliverables: structured outputs win; otherwise file names mentioned in output context
    seen = {}
    for o in outputs:
        seen[o.path] = {"path": o.path, "format": o.format or fmt_of(o.path), "explicit": True}
    for m in FILE_REF.finditer(prompt):
        p = (m.group(1) or m.group(2)).strip()
        before = re.split(r"(?<=[.!?])\s+|\n", prompt[max(0, m.start() - 160):m.start()])[-1]     # current sentence only (dots inside file names are fine)
        if p not in seen and OUT_CTX.search(before) and p not in map(str, files):
            seen[p] = {"path": p, "format": fmt_of(p), "explicit": False}
    plan.deliverables = list(seen.values())
    plan.input_files = [str(f) for f in files]
    plan.units_mentioned = sorted({m.group(1) for m in UNITS.finditer(prompt)})
    plan.standards = sorted({re.sub(r"\s+", " ", m.group(1)) for m in STANDARDS.finditer(prompt)})
    plan.constraints = [c.strip() for c in (m.group(0) for m in CONSTRAINT.finditer(prompt)) if len(c.strip()) > 12][:25]
    has_cad = any(PurePosixPath(str(f).lower()).suffix in CAD_EXT and not str(f).lower().endswith("prompt.json") for f in files)
    wants_ifc = any(d["format"] == "ifc" for d in plan.deliverables)
    if wants_ifc:
        plan.pipeline = "ifc_generate"
    elif has_cad and GEOM_INTENT.search(prompt):
        plan.pipeline = "cad3d"
    else:
        plan.pipeline = "calc_report"
    for d in plan.deliverables:
        plan.acceptance_criteria.append(f"{d['path']} exists, opens as {d['format'] or 'its declared type'} and is non-empty")
    for c in plan.constraints[:8]:
        plan.acceptance_criteria.append(f"constraint addressed: {c[:120]}")
    if wants_ifc:
        plan.acceptance_criteria.append("IFC4 model re-imports and shows zero hard clashes")
    if not plan.deliverables:
        plan.unknowns.append("no explicit deliverable paths found - ask/derive from task text before finishing")
    if not plan.units_mentioned:
        plan.unknowns.append("no units stated in the prompt - verify units in the input files before calculating")
    if not plan.standards:
        plan.unknowns.append("no standard cited - jurisdiction/code edition must come from the input files; do not assume")
    return plan
