"""SECTION 9 - common contract for the discipline-specific analysis modules.

HOW IT WORKS
    A discipline module is a class with `discipline`, `types` (object types it understands) and
    `analyse(obj, ctx)` returning a list of `CheckResult`. Every result states what was
    calculated, what was required, the unit, the standard/method used and a PASS / FAIL /
    DATA_MISSING / PROVISIONAL verdict. Helper `Ctx.prop()` reads an input from the CAD object's
    metadata and records whether it was supplied, derived from geometry or defaulted - defaults
    are ASSUMPTIONS and downgrade a pass to PROVISIONAL so nothing is silently over-trusted.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..core import states as S


@dataclass
class CheckResult:
    component_id: str
    discipline: str
    name: str
    status: str
    calculated: float | None = None
    required: float | None = None
    unit: str = ""
    standard: str = ""
    message: str = ""
    section_id: str = ""               # filled by the verification engine (exact failing section when known)
    missing: list = field(default_factory=list)
    assumptions: list = field(default_factory=list)
    rule_id: str = ""                 # plan 11: which versioned rule produced this result
    rule_version: str = ""
    rule_status: str = ""


class Ctx:
    """Per-object read access to inputs, tracking assumptions."""

    def __init__(self, obj, ref, comp=None):
        self.obj, self.ref, self.comp = obj, ref, comp
        self.assumptions: list = []

    def get(self, key, default=None, assume=None):
        """Return obj.properties[key]; else `default` and (if given) note an assumption."""
        v = self.obj.properties.get(key)
        prov = self.obj.properties.get("_provenance", {}).get(key)
        if prov == "missing":
            v = None                                    # plan 4.3: unreadable/missing dimension is treated as missing
        elif v is not None and prov in ("ai_estimated", "derived_from_scale"):
            note = f"{key}={v} is {prov.replace('_', ' ')} (unconfirmed provenance)"
            if note not in self.assumptions:
                self.assumptions.append(note)           # downgrades PASS -> REVIEW_REQUIRED
        if v is None:
            if default is not None and assume:
                self.assumptions.append(f"{key}={default} ({assume})")
            return default
        return v

    def missing(self, *keys):
        prov = self.obj.properties.get("_provenance", {})
        return [k for k in keys if self.obj.properties.get(k) is None or prov.get(k) == "missing"]

    def result(self, name, ok, calc=None, req=None, unit="", std="", msg="", discipline=""):
        status = (S.PASS if ok else S.FAIL)
        if ok and self.assumptions:
            status = S.PROVISIONAL
        return CheckResult(self.obj.id, discipline, name, status, calc, req, unit, std, msg, assumptions=list(self.assumptions))

    def data_missing(self, name, keys, discipline, std=""):
        return CheckResult(self.obj.id, discipline, name, S.DATA_MISSING, standard=std,
                           message="Required input(s) not supplied: " + ", ".join(keys), missing=list(keys))


class DisciplineModule:
    discipline = "UNCLASSIFIED"
    types: set = set()
    def analyse(self, obj, ref):               # pragma: no cover - interface
        raise NotImplementedError
