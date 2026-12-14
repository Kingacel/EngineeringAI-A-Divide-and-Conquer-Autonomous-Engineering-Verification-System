"""File tools for real project folders (PLE tasks are 6-50 mixed input files).

HOW IT WORKS
    `read_any(path)` returns text for txt/md/csv/json/yaml, PDF (pypdf or PyMuPDF if installed),
    XLSX (openpyxl, all sheets, formulas as values), DOCX (python-docx) and a clear
    'unsupported' note otherwise - never a silent empty string. `run_python` executes agent-written
    code in a subprocess with a timeout inside the writable work dir (the evaluator allows /tmp
    and $HOME only). Paths are confined to the input and output roots.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

MAX_CHARS = 12000


def read_any(path, max_chars=MAX_CHARS, page_from=0):
    p = Path(path); ext = p.suffix.lower()
    try:
        if ext in (".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".py", ".xml", ".dxf", ".ifc"):
            text = p.read_text(errors="replace")
        elif ext == ".pdf":
            try:
                from pypdf import PdfReader
                r = PdfReader(str(p)); text = "\n".join(f"--- page {i+1} ---\n{pg.extract_text() or ''}" for i, pg in enumerate(r.pages))
            except ImportError:
                import fitz
                text = "\n".join(f"--- page {i+1} ---\n{pg.get_text()}" for i, pg in enumerate(fitz.open(str(p))))
            if len(text.strip()) < 50:
                text += "\n[PDF has little extractable text - likely a scanned drawing; use the drawing-to-CAD tools/vision]"
        elif ext in (".xlsx", ".xlsm"):
            import openpyxl
            wb = openpyxl.load_workbook(str(p), data_only=True)
            text = "\n".join(f"--- sheet {ws.title} ({ws.max_row}x{ws.max_column}) ---\n" + "\n".join(
                ",".join("" if c is None else str(c) for c in row) for row in ws.iter_rows(values_only=True)) for ws in wb.worksheets)
        elif ext == ".docx":
            import docx
            d = docx.Document(str(p)); text = "\n".join(x.text for x in d.paragraphs)
            for t in d.tables:
                text += "\n" + "\n".join(" | ".join(c.text for c in r.cells) for r in t.rows)
        else:
            return f"[unsupported file type {ext}; size {p.stat().st_size} bytes]"
    except Exception as e:
        return f"[could not read {p.name}: {type(e).__name__}: {e}]"
    chunk = text[page_from:page_from + max_chars]
    more = f"\n...[{len(text) - page_from - max_chars} more chars; call again with page_from={page_from + max_chars}]" if len(text) > page_from + max_chars else ""
    return chunk + more


def confined(path, roots):
    rp = Path(path).resolve()
    return any(str(rp).startswith(str(Path(r).resolve())) for r in roots)


def run_python(code, cwd, timeout=120):
    try:
        r = subprocess.run([sys.executable, "-c", code], cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
        return {"exit_code": r.returncode, "stdout": r.stdout[-4000:], "stderr": r.stderr[-2000:]}
    except subprocess.TimeoutExpired:
        return {"error": f"timeout after {timeout}s"}
