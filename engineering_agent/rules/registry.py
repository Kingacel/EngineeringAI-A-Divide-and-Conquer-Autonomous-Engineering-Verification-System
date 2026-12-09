"""PLAN SECTION 11 - versioned, traceable engineering rule registry (kept apart from code).

HOW IT WORKS
    A `Rule` carries every field of plan 11.1 (id, discipline, check_type, jurisdiction,
    standard, edition, clause, applicability, required_inputs, thresholds, severity, version,
    validation_status, source). `RuleRegistry` loads rule packs from JSON, answers "which rules
    apply to this object / pair", and produces a `rule_set_version` hash that is stored with
    every analysis run so results are reproducible (plan 25.11).
    Governance: only rules whose validation_status is 'tested' or 'approved' can yield PASS;
    a 'draft' rule can still FAIL something but a pass is reported REVIEW_REQUIRED, and a
    'retired' rule is NOT_APPLICABLE. Missing `required_inputs` -> INCOMPLETE (never PASS).
    Property-threshold rules let an engineer add project criteria as DATA (JSON), no code.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..core import states as S

VALIDATED = {"tested", "approved"}
OPS = {"le": lambda a, b: a <= b, "lt": lambda a, b: a < b, "ge": lambda a, b: a >= b, "gt": lambda a, b: a > b, "eq": lambda a, b: a == b}


@dataclass
class Rule:
    rule_id: str
    rule_name: str
    discipline: str                      # STRUCTURAL | CIVIL | ELECTRICAL | MECHANICAL | PLUMBING | FIRE | MACHINE_DESIGN | ALL
    check_type: str                      # clearance | property_threshold | connectivity | calculation | access
    jurisdiction: str = "project"
    standard_name: str = ""
    edition: str = ""
    clause_reference: str = ""
    applicability: dict = field(default_factory=dict)      # {"object_types": [...], "types_a": [...], "types_b": [...]}
    required_inputs: list = field(default_factory=list)
    calculation_method: str = ""
    thresholds: dict = field(default_factory=dict)         # clearance: {"min_mm":..}; property_threshold: {"property","op","value","unit"}
    severity: str = "Medium"             # Informational | Low | Medium | High | Critical
    version: str = "1"
    validation_status: str = "draft"     # draft | tested | approved | retired
    source_reference: str = ""

    def citation(self):
        return " ".join(x for x in (self.standard_name, self.edition, self.clause_reference) if x) or self.source_reference or self.rule_id


class RuleRegistry:
    def __init__(self):
        self.rules: dict = {}

    # -- loading --------------------------------------------------------------------------
    def add(self, rule: Rule):
        self.rules[rule.rule_id] = rule

    def load_pack(self, path):
        """Load {"rules":[{...Rule fields...}]}; unknown fields are rejected so typos are not silently ignored."""
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        allowed = set(Rule.__dataclass_fields__)
        for r in data["rules"]:
            bad = set(r) - allowed
            if bad:
                raise ValueError(f"rule {r.get('rule_id')}: unknown fields {sorted(bad)}")
            self.add(Rule(**r))
        return len(data["rules"])

    @classmethod
    def from_reference(cls, ref):
        """Wrap the clearance table of ReferenceData as registry rules (illustrative -> draft)."""
        reg = cls()
        for i, r in enumerate(ref.clearance_rules):
            reg.add(Rule(rule_id=f"CLR-{i:03d}-{r['a']}-{r['b']}", rule_name=f"Clearance {r['a']} / {r['b']} ({r['kind']})", discipline="ALL",
                         check_type="clearance", jurisdiction="project" if r.get("source") == "project" else "unspecified",
                         standard_name="Project clearance table" if r.get("source") == "project" else "ILLUSTRATIVE default (not a code value)",
                         applicability={"types_a": [r["a"]], "types_b": [r["b"]]}, thresholds={"min_mm": r["min_mm"], "kind": r["kind"]},
                         severity="Medium", validation_status="approved" if r.get("source") == "project" else "draft",
                         source_reference=r.get("source", "")))
        return reg

    # -- queries --------------------------------------------------------------------------
    def rule_set_version(self) -> str:
        blob = json.dumps([asdict(r) for r in sorted(self.rules.values(), key=lambda r: r.rule_id)], sort_keys=True)
        return hashlib.sha1(blob.encode()).hexdigest()[:10]

    def clearance_rule(self, type_a, type_b):
        """Most specific clearance Rule for the pair: exact types > one wildcard > default; among equals an
        approved rule beats a draft, and later-loaded (project) rules beat earlier ones."""
        best, best_key = None, None
        for order, r in enumerate(self.rules.values()):
            if r.check_type != "clearance" or r.validation_status == "retired":
                continue
            for x, y in ((type_a, type_b), (type_b, type_a)):
                a, b = r.applicability.get("types_a", ["*"])[0], r.applicability.get("types_b", ["*"])[0]
                if a in (x, "*") and b in (y, "*"):
                    key = ((a == x) + (b == y), r.validation_status in VALIDATED, order)
                    if best_key is None or key > best_key:
                        best, best_key = r, key
        return best

    def applicable(self, obj_type, discipline, jurisdiction=None, check_type="property_threshold"):
        out = []
        for r in self.rules.values():
            if r.check_type != check_type:
                continue
            if r.discipline not in ("ALL", discipline):
                continue
            if jurisdiction and r.jurisdiction not in ("project", "unspecified", jurisdiction):
                continue
            types = r.applicability.get("object_types")
            if types and obj_type not in types:
                continue
            out.append(r)
        return out

    # -- execution of data-defined rules -----------------------------------------------------
    def execute_threshold(self, rule: Rule, obj):
        """Return (state, measured, required, message). Never returns PASS for unvalidated rules."""
        if rule.validation_status == "retired":
            return S.NOT_APPLICABLE, None, None, "rule retired"
        miss = [k for k in rule.required_inputs if obj.properties.get(k) is None]
        if miss:
            return S.INCOMPLETE, None, None, "missing inputs: " + ", ".join(miss)
        t = rule.thresholds
        val = obj.properties.get(t["property"])
        if val is None:
            return S.INCOMPLETE, None, t.get("value"), f"missing input: {t['property']}"
        try:
            ok = OPS[t["op"]](float(val), float(t["value"]))
        except (KeyError, ValueError, TypeError) as e:
            return S.ERROR, None, None, f"rule could not execute: {e}"
        if not ok:
            return S.FAIL, float(val), float(t["value"]), f"{t['property']}={val} violates {t['op']} {t['value']} {t.get('unit', '')}"
        if rule.validation_status not in VALIDATED:
            return S.REVIEW_REQUIRED, float(val), float(t["value"]), "passes numerically but rule is still DRAFT - confirm the rule"
        return S.PASS, float(val), float(t["value"]), "ok"
