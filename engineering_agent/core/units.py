"""SECTION 3.2 / Condition 4 - unit handling.

HOW IT WORKS
    All geometry is stored internally in MILLIMETRES. `to_mm` converts a value from any
    recognised length unit. If a model has no recognised unit the importer must NOT guess:
    it returns UNIT_CONFIRMATION_REQUIRED and no engineering calculation runs (spec 3.2).
"""
from __future__ import annotations

LENGTH_TO_MM = {"mm": 1.0, "millimetre": 1.0, "millimeter": 1.0, "cm": 10.0, "m": 1000.0, "metre": 1000.0,
                "meter": 1000.0, "km": 1e6, "in": 25.4, "inch": 25.4, "ft": 304.8, "foot": 304.8, "feet": 304.8}


def normalise_unit(name):
    """Return a canonical unit key, or None when the unit is unknown."""
    if not name:
        return None
    key = str(name).strip().lower().rstrip(".")
    key = {"millimetres": "mm", "millimeters": "mm", "metres": "m", "meters": "m", "inches": "in", "\"": "in",
           "feet": "ft", "'": "ft"}.get(key, key)
    return key if key in LENGTH_TO_MM else None


def to_mm(value: float, unit: str) -> float:
    key = normalise_unit(unit)
    if key is None:
        raise ValueError(f"Unrecognised length unit: {unit!r}")
    return value * LENGTH_TO_MM[key]
