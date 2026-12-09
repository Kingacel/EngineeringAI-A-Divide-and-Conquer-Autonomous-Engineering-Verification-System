"""Deliverable writers, INDEPENDENT validators and the delivery manifest.

HOW IT WORKS
    * `FORMATS` is the honest capability table: for each format whether this project can WRITE it, whether it can
      VALIDATE it, and what the validation really proves. STEP can be validated structurally but is NOT written
      (no trustworthy exporter) - the manifest says so instead of pretending.
    * Writers use only the standard library (so they work in the bare evaluator image) and prefer richer libs (openpyxl,
      python-docx) only when installed. Each writer has a matching validator that RE-OPENS the produced file:
        pdf  -> header, xref/startxref consistency, page count, text extraction (pypdf if installed, else own parser)
        docx -> zip + content-types + XML well-formedness + paragraph count (python-docx too when installed)
        xlsx -> zip + workbook/sheet XML well-formedness + cell count (openpyxl load when installed)
        csv/json -> parse; dxf -> group-code pairs, SECTION/ENDSEC balance, EOF, entity count;
        ifc  -> STEP framing, IFC4 schema line, entity count, re-import through engineering_agent importer
                (+ optional zero-hard-clash check). NOT a substitute for IfcOpenShell/official IFC validation.
    * `DeliveryManifest` records requested path, format, generated path, size, write status, validation status and errors
      per deliverable and is saved as JSON next to the outputs.
"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

FORMATS = {
    "pdf": {"write": True, "validate": True, "proves": "valid PDF structure + extractable text"},
    "docx": {"write": True, "validate": True, "proves": "valid OOXML package, well-formed document.xml, paragraphs counted"},
    "xlsx": {"write": True, "validate": True, "proves": "valid OOXML package, readable sheets/cells"},
    "csv": {"write": True, "validate": True, "proves": "parses with consistent column count"},
    "json": {"write": True, "validate": True, "proves": "parses as JSON"},
    "md": {"write": True, "validate": True, "proves": "non-empty UTF-8 text"},
    "txt": {"write": True, "validate": True, "proves": "non-empty UTF-8 text"},
    "dxf": {"write": True, "validate": True, "proves": "well-formed group-code pairs, balanced sections, EOF, entity count"},
    "ifc": {"write": True, "validate": True, "proves": "IFC4 STEP framing + re-import by this project's reader (axis-aligned extruded boxes only); NOT IfcOpenShell validation"},
    "py": {"write": True, "validate": True, "proves": "parses as Python 3 source (syntax only; not executed)"},
    "png": {"write": False, "validate": True, "proves": "PNG signature only"},
    "jpg": {"write": False, "validate": True, "proves": "JPEG signature only"},
    "yaml": {"write": True, "validate": True, "proves": "non-empty UTF-8 text (YAML syntax not checked without PyYAML)"},
    "step": {"write": False, "validate": True, "proves": "ISO-10303-21 framing only; this project has NO trustworthy STEP exporter"},
}


@dataclass
class ManifestEntry:
    requested_path: str
    format: str
    generated_path: str = ""
    size: int = 0
    write_status: str = "NOT_WRITTEN"          # NOT_WRITTEN | GENERATED | WRITTEN_REMOTE | WRITE_FAILED | UNSUPPORTED
    validation_status: str = "NOT_VALIDATED"   # NOT_VALIDATED | VALID | INVALID | UNSUPPORTED
    errors: list = field(default_factory=list)
    details: dict = field(default_factory=dict)


@dataclass
class DeliveryManifest:
    entries: list = field(default_factory=list)
    protocol_verified: bool = False
    notes: list = field(default_factory=list)

    def entry(self, requested, fmt) -> ManifestEntry:
        e = next((x for x in self.entries if x.requested_path == requested), None)
        if e is None:
            e = ManifestEntry(requested, fmt); self.entries.append(e)
        return e

    def all_ok(self) -> bool:
        return bool(self.entries) and all(e.write_status in ("GENERATED", "WRITTEN_REMOTE") and e.validation_status == "VALID" for e in self.entries)

    def to_json(self) -> str:
        return json.dumps({"protocol_verified": self.protocol_verified, "notes": self.notes, "all_ok": self.all_ok(), "entries": [asdict(e) for e in self.entries]}, indent=2, default=str)


# ================================================================================ writers
def write_text(path, text):
    Path(path).write_text(text, encoding="utf-8")


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")


def write_csv(path, rows, header=None):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if header:
            w.writerow(header)
        w.writerows(rows)


def _xml_text(s) -> str:
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(s)))


def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26); s = chr(65 + r) + s
    return s


def write_xlsx(path, sheets: dict):
    """sheets: {"Sheet name": [[cell, ...], ...]}. Numbers stay numeric; strings are inline (stdlib-only writer)."""
    names = list(sheets) or ["Sheet1"]
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>' +
          "".join(f'<Override PartName="/xl/worksheets/sheet{i+1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(len(names))) + '</Types>')
    rels = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    wb = ('<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' +
          "".join(f'<sheet name="{_xml_text(n)[:31]}" sheetId="{i+1}" r:id="rId{i+1}"/>' for i, n in enumerate(names)) + '</sheets></workbook>')
    wbrels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
              "".join(f'<Relationship Id="rId{i+1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i+1}.xml"/>' for i in range(len(names))) + '</Relationships>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct); z.writestr("_rels/.rels", rels); z.writestr("xl/workbook.xml", wb); z.writestr("xl/_rels/workbook.xml.rels", wbrels)
        for i, n in enumerate(names):
            rows = []
            for r, row in enumerate(sheets.get(n, []), 1):
                cells = []
                for c, v in enumerate(row):
                    ref = f"{_col(c)}{r}"
                    if v is None or v == "":
                        continue
                    if isinstance(v, bool):
                        cells.append(f'<c r="{ref}" t="b"><v>{int(v)}</v></c>')
                    elif isinstance(v, (int, float)):
                        cells.append(f'<c r="{ref}"><v>{v}</v></c>')
                    elif isinstance(v, str) and v.startswith("="):
                        cells.append(f'<c r="{ref}"><f>{_xml_text(v[1:])}</f></c>')
                    else:
                        cells.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{_xml_text(v)}</t></is></c>')
                rows.append(f'<row r="{r}">{"".join(cells)}</row>')
            z.writestr(f"xl/worksheets/sheet{i+1}.xml", '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + "".join(rows) + "</sheetData></worksheet>")


def write_docx(path, title, paragraphs):
    """paragraphs: list of strings; lines starting with '# ' become headings. Stdlib OOXML writer."""
    def para(t, style=None):
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f'<w:p>{ppr}<w:r><w:t xml:space="preserve">{_xml_text(t)}</w:t></w:r></w:p>'
    body = para(title, "Title") + "".join(para(p[2:], "Heading1") if p.startswith("# ") else para(p) for p in paragraphs)
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + body + "<w:sectPr/></w:body></w:document>")
    styles = ('<?xml version="1.0" encoding="UTF-8"?><w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
              '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:rPr><w:b/><w:sz w:val="36"/></w:rPr></w:style>'
              '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style></w:styles>')
    ct = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
          '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>')
    rels = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'
    drels = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>'
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct); z.writestr("_rels/.rels", rels); z.writestr("word/document.xml", doc)
        z.writestr("word/styles.xml", styles); z.writestr("word/_rels/document.xml.rels", drels)


def _pdf_esc(s: str) -> str:
    return s.encode("latin-1", "replace").decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_pdf(path, title, lines, per_page=52, width_chars=95):
    """Plain multi-page text PDF (Helvetica/Courier, stdlib only)."""
    import textwrap
    wrapped = []
    for ln in lines:
        wrapped += textwrap.wrap(str(ln), width_chars) or [""]
    pages = [wrapped[i:i + per_page] for i in range(0, max(len(wrapped), 1), per_page)] or [[]]
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", None, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for i, pg in enumerate(pages):
        pid, cid = 4 + 2 * i, 5 + 2 * i
        kids.append(pid)
        head = [f"BT /F1 14 Tf 50 800 Td ({_pdf_esc(title)}) Tj ET"] if i == 0 else []
        text = ["BT /F1 10 Tf 50 %d Td 13 TL" % (770 if i == 0 else 800)] + [f"({_pdf_esc(l)}) Tj T*" for l in pg] + ["ET"]
        stream = "\n".join(head + text).encode("latin-1", "replace")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {cid} 0 R >>".encode())
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objs[1] = ("<< /Type /Pages /Kids [" + " ".join(f"{k} 0 R" for k in kids) + f"] /Count {len(kids)} >>").encode()
    out, offs = bytearray(b"%PDF-1.4\n"), []
    for n, o in enumerate(objs, 1):
        offs.append(len(out)); out += f"{n} 0 obj\n".encode() + o + b"\nendobj\n"
    x = len(out)
    out += f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode() + "".join(f"{o:010d} 00000 n \n" for o in offs).encode()
    out += f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode()
    Path(path).write_bytes(bytes(out))


def write_dxf(path, model):
    """Minimal ASCII DXF (R12 style): boxes as 12 LINE edges, pipes as LINE segments, layer = object type, plus a TEXT id."""
    from engineering_agent.core.geometry import PipeShape
    ents = []
    def line(layer, a, b):
        ents.extend(["0", "LINE", "8", layer, "10", f"{a[0]:.3f}", "20", f"{a[1]:.3f}", "30", f"{a[2]:.3f}", "11", f"{b[0]:.3f}", "21", f"{b[1]:.3f}", "31", f"{b[2]:.3f}"])
    for o in model.objects:
        layer = re.sub(r"[^A-Za-z0-9_]", "_", o.obj_type.upper() or "GENERIC")
        if isinstance(o.shape, PipeShape):
            for a, b in o.shape.segments():
                line(layer, a, b)
        else:
            b = o.aabb()
            v = [tuple(b.hi[i] if m & (1 << i) else b.lo[i] for i in range(3)) for m in range(8)]
            for a, c in [(0, 1), (2, 3), (4, 5), (6, 7), (0, 2), (1, 3), (4, 6), (5, 7), (0, 4), (1, 5), (2, 6), (3, 7)]:
                line(layer, v[a], v[c])
        c = o.aabb().center
        ents.extend(["0", "TEXT", "8", "IDS", "10", f"{c[0]:.3f}", "20", f"{c[1]:.3f}", "30", f"{c[2]:.3f}", "40", "100", "1", str(o.id)])
    body = ["0", "SECTION", "2", "HEADER", "9", "$ACADVER", "1", "AC1009", "9", "$INSUNITS", "70", "4", "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"] + ents + ["0", "ENDSEC", "0", "EOF"]
    Path(path).write_text("\n".join(body) + "\n", encoding="ascii", errors="replace")


# ================================================================================ validators
def _res(ok, errors=None, **details):
    return ok, list(errors or []), details


def validate_pdf(path):
    data = Path(path).read_bytes()
    if not data.startswith(b"%PDF-"):
        return _res(False, ["missing %PDF header"])
    if b"%%EOF" not in data[-1024:]:
        return _res(False, ["missing %%EOF trailer"])
    try:
        from pypdf import PdfReader
        r = PdfReader(str(path)); n = len(r.pages); text = "".join((p.extract_text() or "") for p in r.pages)
        return _res(n >= 1 and len(text.strip()) > 0, [] if n >= 1 and text.strip() else ["no pages or no extractable text"], pages=n, chars=len(text), checker="pypdf")
    except ImportError:
        pass
    m = re.search(rb"startxref\s+(\d+)", data)
    if not m or data[int(m.group(1)):int(m.group(1)) + 4] != b"xref":
        return _res(False, ["startxref does not point to an xref table"])
    pages = len(re.findall(rb"/Type\s*/Page\b", data))
    texts = len(re.findall(rb"\)\s*Tj", data))
    return _res(pages >= 1 and texts >= 1, [] if pages and texts else ["no pages or no text operators"], pages=pages, text_ops=texts, checker="builtin")


def validate_docx(path):
    try:
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
            if bad:
                return _res(False, [f"corrupt member {bad}"])
            names = set(z.namelist())
            for need in ("[Content_Types].xml", "word/document.xml"):
                if need not in names:
                    return _res(False, [f"missing {need}"])
            root = ET.fromstring(z.read("word/document.xml"))
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        paras = [p for p in root.iter(ns + "p")]
        text = "".join(t.text or "" for t in root.iter(ns + "t"))
        details = {"paragraphs": len(paras), "chars": len(text), "checker": "zip+xml"}
        try:
            import docx
            details["python_docx_paragraphs"] = len(docx.Document(str(path)).paragraphs); details["checker"] = "python-docx"
        except ImportError:
            pass
        return _res(len(text.strip()) > 0, [] if text.strip() else ["document has no text"], **details)
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as e:
        return _res(False, [f"{type(e).__name__}: {e}"])


def validate_xlsx(path):
    try:
        with zipfile.ZipFile(path) as z:
            if z.testzip():
                return _res(False, ["corrupt zip member"])
            names = z.namelist()
            if "xl/workbook.xml" not in names:
                return _res(False, ["missing xl/workbook.xml"])
            ET.fromstring(z.read("xl/workbook.xml"))
            sheets = [n for n in names if n.startswith("xl/worksheets/sheet")]
            if not sheets:
                return _res(False, ["no worksheets"])
            for n in sheets:
                ET.fromstring(z.read(n))
        details = {"sheets": len(sheets), "checker": "zip+xml"}
        try:
            import openpyxl
            wb = openpyxl.load_workbook(str(path)); cells = sum(1 for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None)
            details.update(sheet_names=wb.sheetnames, cells=cells, checker="openpyxl")
            return _res(cells > 0, [] if cells else ["workbook has no non-empty cells"], **details)
        except ImportError:
            return _res(True, **details)
    except (zipfile.BadZipFile, ET.ParseError) as e:
        return _res(False, [f"{type(e).__name__}: {e}"])


def validate_csv(path):
    text = Path(path).read_text(encoding="utf-8")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return _res(False, ["empty csv"])
    widths = {len(r) for r in rows if r}
    return _res(len(widths) == 1, [] if len(widths) == 1 else [f"inconsistent column counts {sorted(widths)}"], rows=len(rows), columns=max(widths) if widths else 0)


def validate_json(path):
    try:
        json.loads(Path(path).read_text(encoding="utf-8")); return _res(True)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return _res(False, [str(e)])


def validate_text(path):
    try:
        t = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        return _res(False, [str(e)])
    return _res(bool(t.strip()), [] if t.strip() else ["empty file"], chars=len(t))


def validate_dxf(path):
    lines = Path(path).read_text(errors="replace").splitlines()
    if len(lines) % 2:
        lines = lines + [""]
    pairs = list(zip(lines[0::2], lines[1::2]))
    errs, depth, ents = [], 0, 0
    for code, val in pairs:
        if not code.strip().lstrip("-").isdigit():
            return _res(False, [f"group code is not an integer: {code!r}"])
        if code.strip() == "0":
            v = val.strip()
            if v == "SECTION": depth += 1
            elif v == "ENDSEC": depth -= 1
            elif v in ("LINE", "LWPOLYLINE", "POLYLINE", "3DFACE", "CIRCLE", "ARC", "TEXT", "INSERT", "POINT"): ents += 1
            if depth < 0:
                errs.append("ENDSEC without SECTION")
    if depth != 0:
        errs.append("unbalanced SECTION/ENDSEC")
    if not pairs or pairs[-1][1].strip() != "EOF":
        errs.append("missing EOF")
    if ents == 0:
        errs.append("no entities")
    return _res(not errs, errs, entities=ents)


def validate_ifc(path, check_clashes=True):
    text = Path(path).read_text(errors="replace")
    errs = []
    if not text.lstrip().startswith("ISO-10303-21;") or "END-ISO-10303-21;" not in text:
        errs.append("missing ISO-10303-21 framing")
    if not re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'IFC4[A-Z0-9_]*'", text):
        errs.append("FILE_SCHEMA is not IFC4")
    n_ent = len(re.findall(r"^#\d+\s*=", text, re.M))
    details = {"entities": n_ent, "checker": "builtin STEP framing + engineering_agent re-import", "ifcopenshell_validated": False}
    if errs or n_ent == 0:
        return _res(False, errs or ["no entities"], **details)
    from engineering_agent.core.model import import_model
    model, state, msg = import_model(path)
    details["reimport_state"] = state; details["reimported_objects"] = len(model.objects) if model else 0
    if state != "READY_FOR_ANALYSIS" or not model or not model.objects:
        return _res(False, [f"re-import failed: {state} {msg}; {getattr(model, 'warnings', [])}"], **details)
    if check_clashes:
        from engineering_agent.analysis.engine import Engine
        r = Engine().analyse(model)
        details["hard_clashes"] = r.summary["geometric_clashes"]
        if r.summary["geometric_clashes"]:
            return _res(False, [f"{r.summary['geometric_clashes']} hard clash(es) in the IFC model"], **details)
    return _res(True, **details)


def validate_step(path):
    t = Path(path).read_text(errors="replace")
    errs = []
    if not t.lstrip().startswith("ISO-10303-21;") or "END-ISO-10303-21;" not in t:
        errs.append("missing ISO-10303-21 framing")
    n = len(re.findall(r"^#\d+\s*=", t, re.M))
    if n == 0:
        errs.append("no entities")
    return _res(not errs, errs, entities=n, note="structural check only")


def validate_py(path):
    import ast
    try:
        ast.parse(Path(path).read_text(encoding="utf-8")); return _res(True, checker="ast.parse")
    except (SyntaxError, UnicodeDecodeError, ValueError) as e:
        return _res(False, [f"{type(e).__name__}: {e}"])


def validate_png(path):
    ok = Path(path).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    return _res(ok, [] if ok else ["missing PNG signature"], checker="signature")


def validate_jpg(path):
    ok = Path(path).read_bytes()[:3] == b"\xff\xd8\xff"
    return _res(ok, [] if ok else ["missing JPEG signature"], checker="signature")


VALIDATORS = {"py": validate_py, "png": validate_png, "jpg": validate_jpg, "yaml": validate_text, "pdf": validate_pdf, "docx": validate_docx, "xlsx": validate_xlsx, "csv": validate_csv, "json": validate_json, "md": validate_text,
              "txt": validate_text, "dxf": validate_dxf, "ifc": validate_ifc, "step": validate_step}


def validate_file(path, fmt):
    """Returns (valid: bool, errors: list, details: dict). Unknown formats are UNSUPPORTED, never 'valid'."""
    p = Path(path)
    if not p.is_file():
        return False, ["file does not exist"], {}
    if p.stat().st_size == 0:
        return False, ["file is empty"], {}
    v = VALIDATORS.get(fmt)
    if v is None:
        return False, [f"no validator for format '{fmt}'"], {"unsupported": True}
    try:
        return v(p)
    except Exception as e:
        return False, [f"validator crashed: {type(e).__name__}: {e}"], {}


def record(manifest: DeliveryManifest, requested: str, fmt: str, local: Path, check_clashes=True) -> ManifestEntry:
    """Validate a generated file and update its manifest entry."""
    e = manifest.entry(requested, fmt)
    e.generated_path = str(local)
    if not local.is_file():
        e.write_status, e.errors = "NOT_WRITTEN", ["file was not generated"]; return e
    e.size, e.write_status = local.stat().st_size, "GENERATED"
    if fmt == "ifc":
        ok, errs, det = validate_ifc(local, check_clashes)
    else:
        ok, errs, det = validate_file(local, fmt)
    e.validation_status = "VALID" if ok else ("UNSUPPORTED" if det.get("unsupported") else "INVALID")
    e.errors, e.details = errs, det
    return e
