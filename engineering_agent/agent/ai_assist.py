"""PLAN SECTION 12 - AI output controls (schema validation, provenance, human review queue).

HOW IT WORKS
    The AI (or any caller) may only hand structured data to the engine, and that data is validated
    here first: types, required fields, enums, numeric ranges, and that every referenced object
    exists in the model. Nothing an AI proposes changes the design directly:
      * classification suggestions below `CONFIDENCE_THRESHOLD` (or lacking evidence) go to the
        REVIEW QUEUE; even confident ones wait for `confirm()` by a person;
      * extracted dimensions carry a provenance label (explicit | derived_from_scale | ai_estimated
        | missing) and a confidence; `ai_estimated`/`derived_from_scale` values make dependent checks
        REVIEW_REQUIRED, `missing` makes them INCOMPLETE (see disciplines/base.py);
      * correction proposals are validated here and then enter the normal propose -> approve -> apply
        workflow (corrections/revisions.py).
    The validator is hand-written (no jsonschema dependency) and intentionally strict.
"""
from __future__ import annotations

from ..data.reference import TYPE_TO_DISCIPLINE

CONFIDENCE_THRESHOLD = 0.8
PROVENANCE = ("explicit", "derived_from_scale", "ai_estimated", "missing")

SCHEMAS = {
    "classification_suggestion": {"object_id": "str", "suggested_type": ("enum", sorted(TYPE_TO_DISCIPLINE)),
                                  "confidence": ("num", 0, 1), "evidence": ("list_str", 1), "provenance": ("enum", PROVENANCE)},
    "extracted_dimension": {"object_id": "str", "name": "str", "value": "num", "unit": ("enum", ["mm", "cm", "m", "in", "ft", "kN", "kPa", "MPa", "kW", "A", "V", "L/s", "m/s"]),
                            "provenance": ("enum", PROVENANCE), "confidence": ("num", 0, 1), "evidence": ("list_str", 1)},
    "correction_proposal": {"operations": ("list_obj", 1), "rationale": "str", "evidence": ("list_str", 1), "expected_effect": "str"},
}


class ValidationError(ValueError):
    pass


def validate(schema_name: str, data: dict) -> dict:
    """Return data if valid, else raise ValidationError listing every problem."""
    schema, errs = SCHEMAS[schema_name], []
    if not isinstance(data, dict):
        raise ValidationError("expected a JSON object")
    for k, rule in schema.items():
        if k not in data:
            errs.append(f"missing field '{k}'"); continue
        v = data[k]
        kind = rule if isinstance(rule, str) else rule[0]
        if kind == "str" and not (isinstance(v, str) and v.strip()):
            errs.append(f"'{k}' must be a non-empty string")
        elif kind == "num":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                errs.append(f"'{k}' must be a number")
            elif not isinstance(rule, str) and len(rule) == 3 and not rule[1] <= v <= rule[2]:
                errs.append(f"'{k}' must be within [{rule[1]}, {rule[2]}]")
        elif kind == "enum" and v not in rule[1]:
            errs.append(f"'{k}'={v!r} not in allowed values")
        elif kind == "list_str" and not (isinstance(v, list) and len(v) >= rule[1] and all(isinstance(x, str) and x.strip() for x in v)):
            errs.append(f"'{k}' must be a list of >= {rule[1]} non-empty strings (cite model objects/evidence)")
        elif kind == "list_obj" and not (isinstance(v, list) and len(v) >= rule[1] and all(isinstance(x, dict) for x in v)):
            errs.append(f"'{k}' must be a list of >= {rule[1]} objects")
    extra = set(data) - set(schema)
    if extra:
        errs.append(f"unexpected fields {sorted(extra)}")
    if errs:
        raise ValidationError("; ".join(errs))
    return data


class ReviewQueue:
    """Human-in-the-loop queue for AI classification suggestions and extracted values."""

    def __init__(self, store_log=None):
        self.items, self.log = [], store_log

    def submit_classification(self, model, data: dict) -> dict:
        data = validate("classification_suggestion", data)
        if data["object_id"] not in model.by_id():
            raise ValidationError(f"unknown object {data['object_id']!r} - AI must cite existing model objects")
        needs_review = data["confidence"] < CONFIDENCE_THRESHOLD or data["provenance"] in ("ai_estimated", "missing")
        item = {"kind": "classification", "data": data, "status": "REVIEW_REQUIRED" if needs_review else "AWAITING_CONFIRMATION", "id": len(self.items) + 1}
        self.items.append(item)
        if self.log:
            self.log("ai_suggestion_queued", "ai-assistant", item=item["id"], status=item["status"])
        return item

    def submit_dimension(self, model, data: dict) -> dict:
        """Store an extracted value with provenance; engine checks treat non-explicit values as unconfirmed."""
        data = validate("extracted_dimension", data)
        obj = model.by_id().get(data["object_id"])
        if obj is None:
            raise ValidationError(f"unknown object {data['object_id']!r}")
        item = {"kind": "dimension", "data": data, "status": "AWAITING_CONFIRMATION", "id": len(self.items) + 1}
        self.items.append(item)
        return item

    def confirm(self, item_id: int, model, user: str):
        """A person accepts the suggestion: classification becomes the object's type; dimension becomes a property
        with its provenance recorded (explicit only if the reviewer overrides provenance via `confirm_explicit`)."""
        item = next(i for i in self.items if i["id"] == item_id)
        d, obj = item["data"], model.by_id()[item["data"]["object_id"]]
        if item["kind"] == "classification":
            obj.obj_type = d["suggested_type"]
            obj.properties.setdefault("_provenance", {})["obj_type"] = "reviewed"
        else:
            obj.properties[d["name"]] = d["value"]       # unit is encoded in the property name (e.g. span_mm); provenance kept alongside
            obj.properties.setdefault("_provenance", {})[d["name"]] = d["provenance"]
        item["status"], item["confirmed_by"] = "CONFIRMED", user
        if self.log:
            self.log("ai_suggestion_confirmed", user, item=item_id)
        return item

    def reject(self, item_id: int, user: str, reason=""):
        item = next(i for i in self.items if i["id"] == item_id)
        item["status"], item["rejected_by"] = "REJECTED", user
        if self.log:
            self.log("ai_suggestion_rejected", user, item=item_id, reason=reason)
        return item
