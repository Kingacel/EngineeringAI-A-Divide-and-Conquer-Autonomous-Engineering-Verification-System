"""SECTIONS 9 and 18 - engineering reference data shared by every discipline.

HOW IT WORKS
    Each table row carries a `source` field:
        "textbook"     physical constants / widely published values (e.g. E of steel)
        "illustrative" plausible default so the pipeline can run end-to-end; it is NOT a code
                       value. Any check that consumes an illustrative value is reported as
                       PROVISIONAL, never PASS, until the project supplies the real table via
                       `ReferenceData.load_overrides(json_path)` (spec 18: never assume one
                       universal requirement applies to every project).
    Overrides are plain JSON: {"clearance_rules": [...], "cable_table": [...], ...}.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

# ---- materials (SI: MPa, kg/m3) --------------------------------------------------------
MATERIALS = {
    "steel_A992": {"E_MPa": 200000.0, "Fy_MPa": 345.0, "Fu_MPa": 450.0, "density": 7850.0, "source": "textbook"},
    "steel_A36": {"E_MPa": 200000.0, "Fy_MPa": 250.0, "Fu_MPa": 400.0, "density": 7850.0, "source": "textbook"},
    "steel_S355": {"E_MPa": 210000.0, "Fy_MPa": 355.0, "Fu_MPa": 490.0, "density": 7850.0, "source": "textbook"},
    "steel_S235": {"E_MPa": 210000.0, "Fy_MPa": 235.0, "Fu_MPa": 360.0, "density": 7850.0, "source": "textbook"},
    "concrete_C30": {"E_MPa": 33000.0, "fck_MPa": 30.0, "density": 2400.0, "source": "illustrative"},
    "aluminium_6061": {"E_MPa": 68900.0, "Fy_MPa": 276.0, "density": 2700.0, "source": "textbook"},
    "steel_4140": {"E_MPa": 205000.0, "Fy_MPa": 655.0, "Fu_MPa": 1020.0, "density": 7850.0, "source": "illustrative"},
}

# ---- cables: copper conductor, ampacity per size (illustrative reference-method column) --
# Resistance is computed from resistivity (physics); ampacity is the ILLUSTRATIVE part.
CABLE_TABLE = [  # mm2, ampacity A (Cu, 3 loaded conductors, 70C insulation, reference method) - illustrative
    {"mm2": 1.5, "amp": 18}, {"mm2": 2.5, "amp": 25}, {"mm2": 4, "amp": 34}, {"mm2": 6, "amp": 43},
    {"mm2": 10, "amp": 60}, {"mm2": 16, "amp": 80}, {"mm2": 25, "amp": 101}, {"mm2": 35, "amp": 126},
    {"mm2": 50, "amp": 153}, {"mm2": 70, "amp": 196}, {"mm2": 95, "amp": 238}, {"mm2": 120, "amp": 276},
    {"mm2": 150, "amp": 319}, {"mm2": 185, "amp": 364}, {"mm2": 240, "amp": 430}, {"mm2": 300, "amp": 497},
]
CABLE_SOURCE = "illustrative"
RHO_CU_20C = 0.017241          # ohm*mm2/m at 20 C (IACS annealed copper) - textbook
RHO_AL_20C = 0.0282            # ohm*mm2/m at 20 C - textbook
ALPHA_CU = 0.00393             # 1/K temperature coefficient - textbook

# ---- clearance rules (mm) between object-type pairs; project rules override -------------
CLEARANCE_RULES = [
    {"a": "beam", "b": "duct", "min_mm": 0, "kind": "hard", "source": "illustrative"},
    {"a": "beam", "b": "pipe", "min_mm": 0, "kind": "hard", "source": "illustrative"},
    {"a": "column", "b": "pipe", "min_mm": 25, "kind": "installation", "source": "illustrative"},
    {"a": "column", "b": "duct", "min_mm": 25, "kind": "installation", "source": "illustrative"},
    {"a": "cable_tray", "b": "pipe", "min_mm": 150, "kind": "safety", "source": "illustrative"},
    {"a": "cable_tray", "b": "duct", "min_mm": 50, "kind": "installation", "source": "illustrative"},
    {"a": "cable", "b": "pipe", "min_mm": 150, "kind": "safety", "source": "illustrative"},
    {"a": "panel", "b": "*", "min_mm": 900, "kind": "maintenance", "source": "illustrative"},
    {"a": "pump", "b": "*", "min_mm": 600, "kind": "maintenance", "source": "illustrative"},
    {"a": "drain", "b": "conduit", "min_mm": 300, "kind": "safety", "source": "illustrative"},
    {"a": "building", "b": "wetland", "min_mm": 30000, "kind": "regulatory_buffer", "source": "illustrative"},
    {"a": "*", "b": "*", "min_mm": 0, "kind": "default", "source": "illustrative"},
]

# Types whose clearance with anything else is a *maintenance access envelope* (spec 11.3 ACCESS_CONFLICT).
ACCESS_ENVELOPE_TYPES = {"panel", "pump", "valve", "air_handling_unit"}

# ---- discipline assignment (spec 8.2) ---------------------------------------------------
TYPE_TO_DISCIPLINE = {
    "beam": "STRUCTURAL", "column": "STRUCTURAL", "slab": "STRUCTURAL", "brace": "STRUCTURAL",
    "joist": "STRUCTURAL", "roof_deck": "STRUCTURAL", "wall": "STRUCTURAL", "shear_wall": "STRUCTURAL",
    "footing": "CIVIL", "ground": "CIVIL", "soil": "CIVIL", "retaining_wall": "CIVIL", "drain": "CIVIL",
    "road": "CIVIL", "wetland": "CIVIL", "building": "CIVIL", "utility": "CIVIL",
    "cable": "ELECTRICAL", "cable_tray": "ELECTRICAL", "conduit": "ELECTRICAL", "panel": "ELECTRICAL",
    "switchboard": "ELECTRICAL", "transformer": "ELECTRICAL", "feeder": "ELECTRICAL", "earthing": "ELECTRICAL",
    "pipe": "MECHANICAL", "duct": "MECHANICAL", "pump": "MECHANICAL", "fan": "MECHANICAL",
    "air_handling_unit": "MECHANICAL", "valve": "MECHANICAL", "cooling_tower": "MECHANICAL",
    "chiller": "MECHANICAL", "pipe_support": "MECHANICAL", "insulation": "MECHANICAL",
    "shaft": "MACHINE_DESIGN", "bearing": "MACHINE_DESIGN", "gear": "MACHINE_DESIGN", "bolt": "MACHINE_DESIGN",
    "spring": "MACHINE_DESIGN", "fastener": "MACHINE_DESIGN",
}
KEYWORD_TO_TYPE = {  # object-name hints used when the CAD type is "generic" (spec 8.1 object name)
    "beam": "beam", "girder": "beam", "column": "column", "slab": "slab", "joist": "joist", "footing": "footing",
    "duct": "duct", "chilled": "pipe", "pipe": "pipe", "pump": "pump", "fan": "fan", "ahu": "air_handling_unit",
    "tray": "cable_tray", "cable": "cable", "conduit": "conduit", "switchboard": "switchboard", "panel": "panel",
    "transformer": "transformer", "shaft": "shaft", "bearing": "bearing", "bolt": "bolt", "wetland": "wetland",
    "drain": "drain", "tower": "cooling_tower",
}

# ---- standards registry (spec 18) -------------------------------------------------------
STANDARDS = [
    {"name": "ASCE 7", "version": "7-16", "jurisdiction": "US", "discipline": "STRUCTURAL",
     "method": "LRFD basic load combinations; flat-roof and drift snow loads", "status": "method_implemented"},
    {"name": "AISC 360", "version": "360-16", "jurisdiction": "US", "discipline": "STRUCTURAL",
     "method": "Column compression (Ch. E), flexure (Ch. F, compact doubly-symmetric simplified)", "status": "method_implemented"},
    {"name": "IEC 60364-5-52", "version": "2009", "jurisdiction": "IEC", "discipline": "ELECTRICAL",
     "method": "Cable ampacity + voltage-drop; ampacity table must be project supplied", "status": "table_required"},
    {"name": "Manning / Darcy-Weisbach", "version": "textbook", "jurisdiction": "any", "discipline": "CIVIL/MECHANICAL",
     "method": "Open-channel/pipe flow; pipe pressure loss", "status": "method_implemented"},
    {"name": "Shigley machine element equations", "version": "textbook", "jurisdiction": "any",
     "discipline": "MACHINE_DESIGN", "method": "Shaft stress, bearing L10, bolt preload", "status": "method_implemented"},
    {"name": "Project clearance table", "version": "user", "jurisdiction": "project", "discipline": "ALL",
     "method": "Clearance rules per object-type pair", "status": "table_required"},
]


class ReferenceData:
    """Mutable copy of the reference tables so a project can override them (spec 18)."""

    def __init__(self):
        self.materials = copy.deepcopy(MATERIALS)
        self.cable_table = copy.deepcopy(CABLE_TABLE)
        self.cable_source = CABLE_SOURCE
        self.clearance_rules = copy.deepcopy(CLEARANCE_RULES)
        self.standards = copy.deepcopy(STANDARDS)

    def load_overrides(self, path):
        """Replace tables with project-supplied values; their `source` becomes 'project'."""
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        if "materials" in d:
            self.materials.update({k: dict(v, source="project") for k, v in d["materials"].items()})
        if "cable_table" in d:
            self.cable_table, self.cable_source = d["cable_table"], "project"
        if "clearance_rules" in d:
            self.clearance_rules = [dict(r, source="project") for r in d["clearance_rules"]] + self.clearance_rules
        return self

    def clearance_rule(self, type_a, type_b):
        """Most specific rule for the pair (exact > wildcard on one side > default)."""
        best, score = None, -1
        for r in self.clearance_rules:
            for x, y in ((type_a, type_b), (type_b, type_a)):
                s = (r["a"] == x) + (r["b"] == y) if (r["a"] in (x, "*") and r["b"] in (y, "*")) else -1
                if s > score:
                    best, score = r, s
        return best

    def material(self, name):
        return self.materials.get(name)
