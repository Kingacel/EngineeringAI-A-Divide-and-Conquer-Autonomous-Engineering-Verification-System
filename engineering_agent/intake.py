"""Automatic, rule-based model intake (no AI): detect format and units, identify parts, extract data."""
import json
import re
import tempfile
from collections import Counter
from pathlib import Path

from .core.geometry import PipeShape
from .core.model import CadModel, CadObject, import_model, model_to_dict
from .data.reference import KEYWORD_TO_TYPE
from .logs import log
from .viewer import export_viewer

latest = {}   # cell viewer page of the last analysed model


def identify(o):
    """Return (type, how it was decided)."""
    if o.obj_type != "generic":
        return o.obj_type, "file"
    for word, kind in KEYWORD_TO_TYPE.items():
        if re.search(rf"(?<![a-z]){word}", o.name.lower()):
            return kind, "name"
    x, y, z = o.aabb().size
    small, mid, big = sorted((x, y, z))
    if big > 4 * mid:
        return ("column" if z == big else "beam"), "shape"
    if mid > 4 * small:
        return ("slab" if z == small else "wall"), "shape"
    return "generic", "unidentified"


def intake(filename, raw: bytes):
    """Run the whole pipeline on uploaded bytes and return everything the page shows."""
    ext = Path(filename).suffix.lower()
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / ("upload" + ext)
        path.write_bytes(raw)
        model, state, message = import_model(path)
        assumed = ""
        if state == "UNIT_CONFIRMATION_REQUIRED":
            # Guess from overall size: a building under 500 units across is in metres.
            assumed = "m" if max(model.bounds().size) < 500 else "mm"
            model, _, message = import_model(path, assumed)
    if model is None or not model.objects:
        log.warning("Could not read %s: %s", filename, message)
        return {"ok": False, "state": state, "message": message}
    parts = []
    for o in model.objects:
        try:
            kind, basis = identify(o)
            b = o.aabb()
        except Exception:
            log.exception("Skipped part %s", o.id)
            continue
        parts.append({"id": o.id, "name": Path(filename).stem if o.name == "upload" else o.name,
                      "type": kind, "basis": basis, "material": o.material or "not in file",
                      "lo": list(b.lo), "hi": list(b.hi), "size": [round(v) for v in b.size],
                      "line": [list(p) for p in o.shape.points] if isinstance(o.shape, PipeShape) else None,
                      "properties": o.properties})
    if not parts:
        return {"ok": False, "state": "IMPORT_FAILED", "message": "No readable parts."}
    latest.clear()
    result = {"ok": True, "name": Path(filename).stem, "message": message, "warnings": model.warnings,
              "rejected": model.invalid_objects, "size": [round(v) for v in model.bounds().size],
              "units": f"{assumed} (assumed, please verify)" if assumed else model.units,
              "counts": dict(Counter(p["type"] for p in parts)), "parts": parts}
    if assumed:
        result["status"] = "Engineering checks not run: the file does not state its units."
    else:
        try:
            from .analysis.engine import Engine
            kinds = {p["id"]: p["type"] for p in parts}
            for o in model.objects:
                o.obj_type = kinds.get(o.id, o.obj_type)
            r = Engine().analyse(model)
            result["status"] = f"Engineering checks: {r.final_status}"
            with tempfile.TemporaryDirectory() as d:
                latest["viewer"] = export_viewer(r, Path(d) / "v.html").read_bytes()
        except Exception:
            log.exception("Engineering checks or cell viewer failed for %s", filename)
            result["status"] = "Engineering checks hit an error (see log). The model is still shown."
    return result


def sample():
    from .building import building_model
    return intake("steel_frame_building.json", json.dumps(model_to_dict(building_model())).encode())
