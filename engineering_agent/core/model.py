"""SECTIONS 3 and 6.4 - CAD object model, importers and validation.

HOW IT WORKS
    `CadObject`  one engineering object (id, name, type, layer, material, shape, free-form
                 `properties` such as span, loads, flow, current ...).
    `CadModel`   a list of CadObjects + units. `import_model(path)` dispatches by extension:
                 .json (native agent format), .obj, .stl (ASCII/binary), .ifc (IFC4 subset
                 written by `export_ifc`; other IFC files import metadata only and are flagged).
    `validate_model` implements spec 3.2 (file, format, geometry, units) and returns the
    state the pipeline must adopt; calculations never start while units are unconfirmed.
    Original files are never modified (spec 20) - corrections produce NEW CadModel versions.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from . import states as S
from .geometry import AABB, BoxShape, MeshShape, PipeShape
from .units import normalise_unit, to_mm

SUPPORTED = {".json", ".obj", ".stl", ".ifc"}
RECOGNISED_BUT_NEEDS_EXTERNAL_IMPORTER = {".step", ".stp", ".iges", ".igs", ".dwg", ".dxf"}


@dataclass
class CadObject:
    id: str
    name: str = ""
    obj_type: str = "generic"          # e.g. beam, column, pipe, duct, cable_tray, pump ...
    layer: str = ""
    material: str = ""
    shape: object = None               # BoxShape | PipeShape | MeshShape
    properties: dict = field(default_factory=dict)
    connects_to: list = field(default_factory=list)   # explicit topological connections (spec 5.4)
    discipline_hint: str = ""          # optional metadata from the CAD file

    def aabb(self): return self.shape.aabb()


@dataclass
class CadModel:
    name: str
    objects: list
    units: str = "mm"                  # units of the ORIGINAL file; geometry here is already in mm
    source_path: str = ""
    version: int = 1
    warnings: list = field(default_factory=list)
    invalid_objects: list = field(default_factory=list)

    def by_id(self): return {o.id: o for o in self.objects}

    def bounds(self):
        box = self.objects[0].aabb()
        for o in self.objects[1:]:
            box = box.union(o.aabb())
        return box

    def fingerprint(self) -> str:
        """Stable hash used by incremental analysis (spec 17.3) to detect changed objects."""
        return hashlib.sha256(json.dumps(model_to_dict(self), sort_keys=True).encode()).hexdigest()[:16]

    def clone(self, version_bump=True):
        c = copy.deepcopy(self)
        if version_bump:
            c.version += 1
        return c


# ---------------------------------------------------------------- native JSON format
def _shape_from_dict(d, factor):
    k = d["kind"]
    if k == "box":
        return BoxShape(AABB(tuple(v * factor for v in d["lo"]), tuple(v * factor for v in d["hi"])))
    if k == "pipe":
        return PipeShape([tuple(v * factor for v in p) for p in d["points"]], d["radius"] * factor)
    if k == "mesh":
        return MeshShape([tuple(v * factor for v in p) for p in d["vertices"]], [tuple(t) for t in d["triangles"]])
    raise ValueError(f"unknown shape kind {k!r}")


def _shape_to_dict(s):
    if s.kind == "box":
        return {"kind": "box", "lo": list(s.box.lo), "hi": list(s.box.hi)}
    if s.kind == "pipe":
        return {"kind": "pipe", "points": [list(p) for p in s.points], "radius": s.radius}
    return {"kind": "mesh", "vertices": [list(v) for v in s.vertices], "triangles": [list(t) for t in s.triangles]}


def model_to_dict(m: CadModel):
    """Serialise (geometry always in mm)."""
    return {"name": m.name, "units": "mm", "version": m.version, "objects": [
        {"id": o.id, "name": o.name, "type": o.obj_type, "layer": o.layer, "material": o.material,
         "shape": _shape_to_dict(o.shape), "properties": o.properties, "connects_to": o.connects_to,
         "discipline": o.discipline_hint} for o in m.objects]}


def _from_json(path: Path, unit_override=None):
    data = json.loads(path.read_text(encoding="utf-8"))
    unit = normalise_unit(unit_override) or normalise_unit(data.get("units"))
    f = to_mm(1.0, unit) if unit else 1.0          # unknown units: parse as-is but demand confirmation below
    objs, bad = [], []
    for d in data.get("objects", []):
        try:
            objs.append(CadObject(d["id"], d.get("name", d["id"]), d.get("type", "generic"), d.get("layer", ""),
                                  d.get("material", ""), _shape_from_dict(d["shape"], f), d.get("properties", {}),
                                  d.get("connects_to", []), d.get("discipline", "")))
        except (KeyError, ValueError, TypeError) as e:     # incomplete / invalid geometry (spec 3.2 cond. 3)
            bad.append({"id": d.get("id", "?"), "reason": str(e)})
    return CadModel(data.get("name", path.stem), objs, unit or "", str(path), invalid_objects=bad), (None if unit else "units")


# ---------------------------------------------------------------- OBJ / STL (units must be supplied)
def _from_obj(path: Path, unit):
    verts, tris, objs, cur = [], [], [], "obj"
    groups = {}
    for line in path.read_text(errors="replace").splitlines():
        p = line.split()
        if not p:
            continue
        if p[0] == "v":
            verts.append(tuple(float(x) for x in p[1:4]))
        elif p[0] in ("o", "g") and len(p) > 1:
            cur = p[1]
        elif p[0] == "f":
            idx = [int(t.split("/")[0]) - 1 for t in p[1:]]
            for i in range(1, len(idx) - 1):                  # fan triangulation
                groups.setdefault(cur, []).append((idx[0], idx[i], idx[i + 1]))
    f = to_mm(1.0, unit) if normalise_unit(unit) else 1.0
    for name, t in groups.items():
        used = sorted({i for tri in t for i in tri}); remap = {v: n for n, v in enumerate(used)}
        objs.append(CadObject(name, name, "generic", shape=MeshShape([tuple(c * f for c in verts[i]) for i in used],
                                                                       [tuple(remap[i] for i in tr) for tr in t])))
    return CadModel(path.stem, objs, normalise_unit(unit) or "", str(path)), (None if normalise_unit(unit) else "units")


def _from_stl(path: Path, unit):
    raw = path.read_bytes()
    tris, verts = [], []
    if raw[:5] == b"solid" and b"facet" in raw[:400]:
        pts = [tuple(float(x) for x in m.groups()) for m in re.finditer(
            rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", raw)]
    else:
        n = struct.unpack("<I", raw[80:84])[0]; pts = []
        for i in range(n):
            rec = struct.unpack("<12fH", raw[84 + i * 50: 134 + i * 50]); pts += [rec[3:6], rec[6:9], rec[9:12]]
    f = to_mm(1.0, unit) if normalise_unit(unit) else 1.0
    for i in range(0, len(pts) - 2, 3):
        base = len(verts); verts += [tuple(c * f for c in p) for p in pts[i:i + 3]]; tris.append((base, base + 1, base + 2))
    obj = CadObject(path.stem, path.stem, "generic", shape=MeshShape(verts, tris)) if tris else None
    return CadModel(path.stem, [obj] if obj else [], normalise_unit(unit) or "", str(path)), (None if normalise_unit(unit) else "units")


# ---------------------------------------------------------------- IFC4 (subset writer + reader)
IFC_CLASS = {"beam": "IFCBEAM", "column": "IFCCOLUMN", "slab": "IFCSLAB", "wall": "IFCWALL", "footing": "IFCFOOTING",
             "pipe": "IFCPIPESEGMENT", "duct": "IFCDUCTSEGMENT", "cable_tray": "IFCCABLECARRIERSEGMENT",
             "cable": "IFCCABLESEGMENT", "pump": "IFCPUMP", "fan": "IFCFAN", "panel": "IFCELECTRICDISTRIBUTIONBOARD",
             "building": "IFCBUILDING"}
IFC_TO_TYPE = {v: k for k, v in IFC_CLASS.items()}
IFC_TO_TYPE["IFCBUILDINGELEMENTPROXY"] = "generic"


def export_ifc(model: CadModel, path) -> Path:
    """Write box-shaped objects as IFC4 (IfcExtrudedAreaSolid on a rectangle profile).

    Only axis-aligned boxes are exported; pipes/meshes are exported as their bounding box and
    listed in a header comment. Validate the result with an external IFC checker before use.
    """
    lines, n = [], [0]
    def add(text):
        n[0] += 1; lines.append(f"#{n[0]}={text};"); return n[0]
    ctx = add("IFCGEOMETRICREPRESENTATIONCONTEXT($,'Model',3,1.E-05,#%d,$)" % (n[0] + 2))
    pt0 = add("IFCCARTESIANPOINT((0.,0.,0.))")
    wcs = add(f"IFCAXIS2PLACEMENT3D(#{pt0},$,$)")
    # NOTE: context refers to #wcs; fix the forward reference by rewriting line 1 after wcs exists.
    lines[0] = f"#{ctx}=IFCGEOMETRICREPRESENTATIONCONTEXT($,'Model',3,1.E-05,#{wcs},$);"
    unit = add("IFCSIUNIT(*,.LENGTHUNIT.,.MILLI.,.METRE.)")
    units = add(f"IFCUNITASSIGNMENT((#{unit}))")
    proj = add(f"IFCPROJECT('{model.name[:20]}',$,'{model.name}',$,$,$,$,(#{ctx}),#{units})")
    for o in model.objects:
        b = o.aabb(); sx, sy, sz = b.size; cx, cy, _ = b.center
        p = add(f"IFCCARTESIANPOINT(({cx:.3f},{cy:.3f},{b.lo[2]:.3f}))")
        ax = add(f"IFCAXIS2PLACEMENT3D(#{p},$,$)")
        lp = add(f"IFCLOCALPLACEMENT($,#{ax})")
        p2 = add("IFCCARTESIANPOINT((0.,0.))")
        a2 = add(f"IFCAXIS2PLACEMENT2D(#{p2},$)")
        prof = add(f"IFCRECTANGLEPROFILEDEF(.AREA.,$,#{a2},{sx:.3f},{sy:.3f})")
        d = add("IFCDIRECTION((0.,0.,1.))")
        ext = add(f"IFCEXTRUDEDAREASOLID(#{prof},#{wcs},#{d},{sz:.3f})")
        rep = add(f"IFCSHAPEREPRESENTATION(#{ctx},'Body','SweptSolid',(#{ext}))")
        pds = add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{rep}))")
        cls = IFC_CLASS.get(o.obj_type, "IFCBUILDINGELEMENTPROXY")
        add(f"{cls}('{o.id}',$,'{o.name or o.id}',$,$,#{lp},#{pds},$)")
    body = "\n".join(lines)
    text = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('ViewDefinition [CoordinationView]'),'2;1');\n"
            f"FILE_NAME('{Path(path).name}','',(''),(''),'engineering_agent','engineering_agent','');\n"
            "FILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n" + body + "\nENDSEC;\nEND-ISO-10303-21;\n")
    Path(path).write_text(text, encoding="utf-8")
    return Path(path)


def _from_ifc(path: Path):
    text = path.read_text(errors="replace")
    ents = {int(m.group(1)): (m.group(2).upper(), m.group(3)) for m in re.finditer(
        r"#(\d+)\s*=\s*(\w+)\s*\((.*?)\)\s*;", text, re.S)}
    unit_m = re.search(r"IFCSIUNIT\(\*,\.LENGTHUNIT\.,(\.\w+\.|\$),\.METRE\.\)", text)
    prefix = unit_m.group(1) if unit_m else None
    unit = {".MILLI.": "mm", ".CENTI.": "cm", "$": "m"}.get(prefix) if unit_m else None
    f = to_mm(1.0, unit) if unit else 1.0
    refs = lambda s: [int(x) for x in re.findall(r"#(\d+)", s)]
    objs, warnings = [], []
    for eid, (cls, args) in ents.items():
        if cls not in IFC_TO_TYPE:
            continue
        a = [x.strip() for x in re.split(r",(?![^()]*\))", args)]
        gid, name = a[0].strip("'"), a[2].strip("'") if len(a) > 2 else a[0].strip("'")
        shape = None
        try:                                   # resolve placement -> point, representation -> extrusion
            lp = ents[int(a[5].lstrip("#"))]; ax = ents[refs(lp[1])[0]]; pt = ents[refs(ax[1])[0]]
            o = [float(x) * f for x in re.findall(r"-?\d+\.?\d*(?:[Ee][-+]?\d+)?", pt[1])]
            pds = ents[int(a[6].lstrip("#"))]; rep = ents[refs(pds[1])[0]]; ext = ents[refs(rep[1])[-1]]
            if ext[0] == "IFCSHAPEREPRESENTATION":
                ext = ents[refs(ext[1].split("(", 1)[-1])[0]]
            eargs = re.split(r",(?![^()]*\))", ext[1]); prof = ents[int(eargs[0].strip().lstrip("#"))]
            pa = re.split(r",(?![^()]*\))", prof[1]); sx, sy = float(pa[3]) * f, float(pa[4]) * f
            depth = float(eargs[3]) * f
            shape = BoxShape(AABB((o[0] - sx / 2, o[1] - sy / 2, o[2]), (o[0] + sx / 2, o[1] + sy / 2, o[2] + depth)))
        except (KeyError, IndexError, ValueError):
            warnings.append(f"{gid}: IFC geometry not in the supported extruded-rectangle subset; object skipped")
        if shape:
            objs.append(CadObject(gid, name, IFC_TO_TYPE[cls], shape=shape))
    m = CadModel(path.stem, objs, unit or "", str(path), warnings=warnings)
    return m, (None if unit else "units")


# ---------------------------------------------------------------- public entry point + validation
def import_model(path, unit=None):
    """Return (model_or_None, state, message). Implements spec 3.2 conditions 1-4."""
    if not path or not Path(path).exists():
        return None, S.IMPORT_FAILED, "No file was provided (or file does not exist)."
    p = Path(path); ext = p.suffix.lower()
    if ext in RECOGNISED_BUT_NEEDS_EXTERNAL_IMPORTER:
        return None, S.UNSUPPORTED_FORMAT, (f"{ext} needs an external CAD importer (FreeCAD/ODA/IfcOpenShell); "
                                            "export to .ifc, .json, .obj or .stl and retry.")
    if ext not in SUPPORTED:
        return None, S.UNSUPPORTED_FORMAT, f"Unsupported file format {ext!r}. Supported: {sorted(SUPPORTED)}"
    try:
        if ext == ".json":
            model, need = _from_json(p, unit)          # a user-supplied unit resolves UNIT_CONFIRMATION_REQUIRED
        elif ext == ".obj":
            model, need = _from_obj(p, unit)
        elif ext == ".stl":
            model, need = _from_stl(p, unit)
        else:
            model, need = _from_ifc(p)
    except Exception as e:                              # corrupt file
        return None, S.IMPORT_FAILED, f"Could not parse {p.name}: {e}"
    return validate_model(model, need)


def validate_model(model: CadModel, need=None):
    """Spec 3.2: geometry check, then units check. Returns (model, state, message)."""
    if not model.objects and not model.invalid_objects:
        return model, S.IMPORT_FAILED, "Model contains no usable geometry."
    if not model.objects:
        return model, S.IMPORT_FAILED, f"All objects invalid: {model.invalid_objects}"
    if need == "units" or not model.units:
        return model, S.UNIT_CONFIRMATION_REQUIRED, "Model units unknown - confirm units; no calculations will run."
    msg = "Model validated."
    if model.invalid_objects:
        msg += f" {len(model.invalid_objects)} invalid object(s) recorded and excluded."
    return model, S.READY_FOR_ANALYSIS, msg
