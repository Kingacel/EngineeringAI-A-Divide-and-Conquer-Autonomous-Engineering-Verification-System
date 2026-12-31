"""PLAN SECTION 16 - REST API (stdlib only; mirrors the proposed endpoint table).

HOW IT WORKS
    `python -m engineering_agent.api.server --port 8000` serves the plan's endpoints with
    http.server (the plan suggests FastAPI for production; the route table here is the same, so
    a FastAPI port is mechanical). State lives in `Service` (ProjectStore per project).
    Security basics from plan 20: body size cap, JSON only, uploaded models are validated by the
    normal importer (no server paths are ever read from API input), originals are written once
    to a read-only content-addressed file, approvals need an authorised role, and when
    AEC_API_TOKENS="token:user:role,..." is set every request needs `Authorization: Bearer <token>`
    (the role comes from the token, never from the request body). Without tokens it is dev mode and
    binds to 127.0.0.1 only. No rate limiting / TLS here - put a gateway in front for production.

    Routes: POST /api/projects | GET /api/projects/{id} | POST /api/projects/{id}/models |
    GET /api/models/{rev} | POST /api/models/{rev}/process | GET /api/models/{rev}/objects |
    POST /api/models/{rev}/spatial-index | GET /api/cells/{cell_id} | POST /api/cells/{cell_id}/scan |
    POST /api/analysis-runs | GET /api/analysis-runs/{id} | GET /api/analysis-runs/{id}/results |
    POST /api/changes | POST /api/changes/{id}/approve | POST /api/changes/{id}/apply | POST /api/reports
    cell_id = "<rev>@q1,q2,q3"; rev = "<project>.<R#>".
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import mimetypes
import os
import re
import tempfile
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from ..analysis.report import build_report, result_to_dict
from ..core import states as S
from ..core.model import import_model
from ..corrections.revisions import ProjectStore
from ..intake import intake, latest, sample
from ..logs import log, recent

ROOT = Path(__file__).resolve().parents[2]
from ..spatial.matrix import segment_model

MAX_BODY = 5 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, code, msg): self.code, self.msg = code, msg


class Service:
    def __init__(self, storage: Path | None = None):
        self.projects: dict = {}
        self.storage = Path(storage or tempfile.mkdtemp(prefix="aec_storage_"))
        self.runs: dict = {}

    def store_of(self, rev_id):
        pid, _, r = rev_id.partition(".")
        if pid not in self.projects or r not in self.projects[pid].revisions:
            raise ApiError(404, f"unknown revision {rev_id}")
        return self.projects[pid], r

    def create_project(self, b):
        pid = f"P{len(self.projects) + 1}"
        self.projects[pid] = ProjectStore(b.get("project_name", pid), b.get("jurisdiction", "unspecified"))
        self.projects[pid].meta = {k: b.get(k) for k in ("description", "units", "coordinate_reference")}
        self.projects[pid].log("project_created", project_name=b.get("project_name"))
        return {"project_id": pid, "status": "created"}

    def upload(self, pid, b):
        if pid not in self.projects:
            raise ApiError(404, "unknown project")
        raw = json.dumps(b["model"], sort_keys=True).encode()
        sha = hashlib.sha256(raw).hexdigest()
        d = self.storage / pid; d.mkdir(parents=True, exist_ok=True)
        f = d / f"{sha[:16]}.json"
        if not f.exists():                                     # immutable, content-addressed original
            f.write_bytes(raw); os.chmod(f, 0o444)
        model, state, msg = import_model(f, b.get("unit"))
        if state != S.READY_FOR_ANALYSIS:
            raise ApiError(422, f"{state}: {msg}")
        st = self.projects[pid]
        rev = st.add_revision(model, st.current_id, note="upload " + sha[:8])
        return {"revision_id": f"{pid}.{rev.revision_id}", "import_status": state, "message": msg, "checksum": sha[:16], "objects": len(model.objects)}


def route(svc: Service, method, path, body, user, role):
    parts = [p for p in path.strip("/").split("/")]
    if parts[:1] != ["api"]:
        raise ApiError(404, "not found")
    p = parts[1:]
    if method == "POST" and p == ["projects"]:
        return svc.create_project(body)
    if method == "GET" and len(p) == 2 and p[0] == "projects":
        st = svc.projects.get(p[1]) or (_ for _ in ()).throw(ApiError(404, "unknown project"))
        return {"project_id": p[1], "name": st.name, "jurisdiction": st.jurisdiction, "revisions": list(st.revisions), "safety_level": st.safety_level}
    if method == "POST" and len(p) == 3 and p[0] == "projects" and p[2] == "models":
        return svc.upload(p[1], body)
    if p[:1] == ["models"] and len(p) >= 2:
        st, r = svc.store_of(p[1]); rev = st.revisions[r]
        if method == "GET" and len(p) == 2:
            return {"revision_id": p[1], "number": rev.number, "parent": rev.parent_id, "checksum": rev.checksum, "objects": len(rev.model.objects), "units_original": rev.model.units, "note": rev.note}
        if method == "POST" and p[2:] == ["process"]:
            return {"revision_id": p[1], "state": S.READY_FOR_ANALYSIS, "warnings": rev.model.warnings, "invalid_objects": rev.model.invalid_objects}
        if method == "GET" and p[2:] == ["objects"]:
            return [{"object_id": o.id, "name": o.name, "type": o.obj_type, "bounding_box": [list(o.aabb().lo), list(o.aabb().hi)]} for o in rev.model.objects]
        if method == "POST" and p[2:] == ["spatial-index"]:
            m = segment_model(rev.model, float(body.get("cell_mm", 1000)))
            rev.spatial = m
            return {"cells": len(m.sections), "occupied": len(m.occupied()), "dims": m.dims, "cell_mm": m.cell}
    if p[:1] == ["cells"] and len(p) >= 2:
        rev_id, _, q = p[1].partition("@")
        st, r = svc.store_of(rev_id); rev = st.revisions[r]
        m = getattr(rev, "spatial", None) or ((rev.result.matrix) if rev.result else None)
        if m is None:
            raise ApiError(409, "build the spatial index first")
        qt = tuple(int(x) for x in q.split(","))
        if method == "GET" and len(p) == 2:
            s = m.sections.get(qt)
            return {"cell_id": p[1], "q": qt, "bounds": [list(m.cell_bounds(qt).lo), list(m.cell_bounds(qt).hi)], "object_ids": sorted(s.fragments) if s else [], "occupancy_count": len(s.fragments) if s else 0}
        if method == "POST" and p[2:] == ["scan"]:
            return m.scan_neighbourhood(qt, body.get("radius_mm"))
    if method == "POST" and p == ["analysis-runs"]:
        st, r = svc.store_of(body["revision_id"]); res = st.analyse(r)
        rid = f"A{len(svc.runs) + 1}"; svc.runs[rid] = (st, r)
        return {"analysis_run_id": rid, "status": "complete", "final_status": res.final_status, "rule_set_version": st.engine.registry.rule_set_version()}
    if p[:1] == ["analysis-runs"] and len(p) >= 2:
        st, r = svc.runs.get(p[1]) or (_ for _ in ()).throw(ApiError(404, "unknown run"))
        res = st.revisions[r].result
        if method == "GET" and len(p) == 2:
            return {"analysis_run_id": p[1], "status": "complete", "final_status": res.final_status, "summary": res.summary}
        if method == "GET" and p[2:] == ["results"]:
            return {"checks": [c.__dict__ for c in res.checks], "clearances": res.clearances, "conflicts": res.conflicts, "errors": res.errors}
    if method == "POST" and p == ["changes"]:
        st, r = svc.store_of(body["revision_id"])
        ch = st.propose_change(body["operations"], body.get("description", ""), user or body.get("proposed_by", "api"), r)
        return {**{k: v for k, v in asdict(ch).items()}, "revision_id": body["revision_id"]}
    if p[:1] == ["changes"] and len(p) == 3 and method == "POST":
        st = next((s for s in svc.projects.values() if p[1] in s.changes), None)
        if st is None:
            raise ApiError(404, "unknown change")
        try:
            if p[2] == "approve":
                return asdict(st.approve(p[1], user or body.get("user", ""), role or body.get("role", "")))
            if p[2] == "apply":
                rev = st.apply(p[1], user or "api")
                pid = next(k for k, v in svc.projects.items() if v is st)
                return {"new_revision_id": f"{pid}.{rev.revision_id}", "final_status": rev.result.final_status}
        except PermissionError as e:
            raise ApiError(403, str(e))
    if method == "POST" and p == ["reports"]:
        st, r = svc.store_of(body["revision_id"]); res = st.revisions[r].result or st.analyse(r)
        return {"format": "markdown", "report": build_report(res, st.name), "audit_events": len(st.audit)}
    raise ApiError(404, "not found")


def make_handler(svc, tokens):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, obj):
            data = json.dumps(obj, default=str).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

        def _handle(self, method):
            try:
                user = role = ""
                if tokens:
                    tok = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
                    hit = next(((u, r) for t, (u, r) in tokens.items() if hmac.compare_digest(t, tok)), None)
                    if not hit:
                        return self._send(401, {"error": "authentication required"})
                    user, role = hit
                url = self.path.split("?")[0]
                if method == "GET" and url == "/api/log":
                    return self._send(200, list(recent))
                if method == "GET" and url == "/api/sample":
                    return self._send(200, sample())
                n = int(self.headers.get("Content-Length") or 0)
                if n > MAX_BODY:
                    return self._send(413, {"error": "body too large"})
                if method == "POST" and url == "/api/intake":   # custom header blocks cross-site posts
                    name = self.headers.get("X-Filename")
                    if not name:
                        return self._send(400, {"error": "X-Filename header required"})
                    return self._send(200, intake(unquote(name), self.rfile.read(n)))
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                self._send(200, route(svc, method, self.path.split("?")[0], body, user, role))
            except ApiError as e:
                log.warning("%s %s: %s", method, self.path, e.msg)
                self._send(e.code, {"error": e.msg})
            except (KeyError, ValueError, TypeError, json.JSONDecodeError) as e:
                log.exception("Bad request %s %s", method, self.path)
                self._send(400, {"error": f"{type(e).__name__}: {e}"})
            except Exception as e:                                   # never leak a stack trace
                log.exception("Failed %s %s", method, self.path)
                self._send(500, {"error": "internal error", "type": type(e).__name__})

        def _page(self, data, kind="text/html; charset=utf-8"):
            self.send_response(200); self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

        def do_GET(self):
            url = self.path.split("?")[0]
            try:
                if url == "/":
                    return self._page((ROOT / "engineering_agent" / "intake.html").read_bytes())
                if url == "/viewer" and not tokens:
                    return self._page(latest.get("viewer") or b"Upload a model with stated units first.")
                top = url.strip("/").split("/")[0]
                if top in ("site", "docs") or url == "/buildings.png":
                    f = (ROOT / url.lstrip("/")).resolve()
                    if f.is_dir():
                        f = f / "index.html"
                    allowed = f == ROOT / "buildings.png" or any(f.is_relative_to(ROOT / d) for d in ("site", "docs"))
                    if allowed and f.is_file():
                        return self._page(f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")
                    log.warning("Missing page %s", url)
                    return self._send(404, {"error": "not found"})
                self._handle("GET")
            except Exception:
                log.exception("Failed GET %s", url)
                try:
                    self._send(500, {"error": "internal error"})
                except OSError:
                    pass                                             # browser already disconnected

        def do_POST(self): self._handle("POST")
        def log_message(self, *a): pass
    return H


def parse_tokens(spec):
    out = {}
    for item in filter(None, (spec or "").split(",")):
        t, u, r = item.split(":"); out[t] = (u, r)
    return out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--port", type=int, default=8000); ap.add_argument("--host")
    a = ap.parse_args()
    tokens = parse_tokens(os.environ.get("AEC_API_TOKENS"))
    host = a.host or ("0.0.0.0" if tokens else "127.0.0.1")
    print(f"AEC-Verify API on {host}:{a.port} ({'token auth' if tokens else 'DEV MODE - no auth, localhost only'})")
    ThreadingHTTPServer((host, a.port), make_handler(Service(), tokens)).serve_forever()


if __name__ == "__main__":
    main()
