"""SECTION 8 - engineering component classification.

HOW IT WORKS
    Evidence is combined in priority order: (1) explicit object type from the CAD file,
    (2) discipline hint metadata, (3) keywords in the object name / layer, (4) geometry shape
    (a PipeShape with no other clue is probably a pipe/duct/cable). Each rule has a confidence;
    low confidence (< 0.5) or no match -> UNCLASSIFIED + manual/AI-assisted classification
    request (spec 8.2). Objects whose type belongs to several disciplines (e.g. footing = civil
    + structural) get secondary disciplines and `needs_cross_discipline_review`.
"""
from __future__ import annotations

from ..data.reference import KEYWORD_TO_TYPE, TYPE_TO_DISCIPLINE

MULTI = {"footing": ["STRUCTURAL"], "wall": ["CIVIL"], "shear_wall": ["CIVIL"], "pump": ["ELECTRICAL"],
         "fan": ["ELECTRICAL"], "air_handling_unit": ["ELECTRICAL"], "cooling_tower": ["ELECTRICAL", "CIVIL"],
         "chiller": ["ELECTRICAL"], "transformer": ["MECHANICAL"]}


def classify(obj) -> dict:
    otype, conf, why = obj.obj_type, 1.0, "explicit CAD type"
    if otype in ("generic", "", None) or otype not in TYPE_TO_DISCIPLINE:
        text = f"{obj.name} {obj.layer}".lower()
        hit = next((t for k, t in KEYWORD_TO_TYPE.items() if k in text), None)
        if hit:
            otype, conf, why = hit, 0.7, "keyword in name/layer"
        elif obj.shape is not None and obj.shape.kind == "pipe":
            otype, conf, why = "pipe", 0.4, "linear round shape (weak evidence)"
        else:
            otype, conf, why = "generic", 0.0, "no evidence"
    disc = TYPE_TO_DISCIPLINE.get(otype)
    if obj.discipline_hint and not disc:
        disc, conf, why = obj.discipline_hint.upper(), max(conf, 0.6), "discipline metadata"
    if not disc or conf < 0.5:
        # Low-confidence guess is still recorded but the object is routed to manual review.
        return {"name": obj.name or obj.id, "type": otype, "discipline": "UNCLASSIFIED", "secondary": [],
                "confidence": conf, "reason": why + "; manual or AI-assisted classification requested",
                "needs_cross_discipline_review": False, "suggested_discipline": disc}
    sec = MULTI.get(otype, [])
    return {"name": obj.name or obj.id, "type": otype, "discipline": disc, "secondary": sec, "confidence": conf,
            "reason": why, "needs_cross_discipline_review": bool(sec), "suggested_discipline": disc}
