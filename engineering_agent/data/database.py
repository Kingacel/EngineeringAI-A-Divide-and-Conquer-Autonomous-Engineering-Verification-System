"""SECTION 16 - SQLite persistence for a full analysis run.

HOW IT WORKS
    `EngineeringDB` creates the entity tables named in the spec (Models, Spatial_Sections,
    Components, Section_Components, Section_Neighbours, Component_Connections,
    Engineering_Properties, Analysis_Results, Clearance_Results, Engineering_Conflicts, Errors,
    Model_Modifications, System_States) and `save_run()` writes one `AnalysisResult` into them.
    Using SQLite (stdlib) keeps the system dependency-free and makes every result queryable and
    traceable (spec 20). A separate `Standards` table stores the registry from reference.py.
"""
from __future__ import annotations

import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS Models(model_id TEXT PRIMARY KEY, model_name TEXT, file_format TEXT, file_path TEXT,
  model_units TEXT, import_status TEXT, analysis_status TEXT, version INTEGER, fingerprint TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS Spatial_Sections(section_id TEXT, model_id TEXT, q1 INT, q2 INT, q3 INT,
  min_x REAL, max_x REAL, min_y REAL, max_y REAL, min_z REAL, max_z REAL, section_status TEXT, verification TEXT);
CREATE TABLE IF NOT EXISTS Components(component_id TEXT, model_id TEXT, component_name TEXT, component_type TEXT,
  discipline TEXT, geometry_reference TEXT, bounding_box TEXT, classification_confidence REAL, component_status TEXT);
CREATE TABLE IF NOT EXISTS Section_Components(section_id TEXT, component_id TEXT, geometry_fragment_reference TEXT);
CREATE TABLE IF NOT EXISTS Section_Neighbours(section_id TEXT, neighbour_section_id TEXT, relationship_type TEXT, connectivity_status TEXT);
CREATE TABLE IF NOT EXISTS Component_Connections(connection_id INTEGER PRIMARY KEY AUTOINCREMENT, component_id_a TEXT,
  component_id_b TEXT, connection_type TEXT, connection_status TEXT);
CREATE TABLE IF NOT EXISTS Engineering_Properties(property_id INTEGER PRIMARY KEY AUTOINCREMENT, component_id TEXT,
  property_name TEXT, property_value TEXT, measurement_unit TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS Analysis_Results(result_id INTEGER PRIMARY KEY AUTOINCREMENT, component_id TEXT, section_id TEXT,
  discipline TEXT, calculation_type TEXT, calculated_value REAL, required_value REAL, verification_status TEXT,
  standard TEXT, message TEXT, rule_id TEXT, rule_version TEXT, rule_status TEXT);
CREATE TABLE IF NOT EXISTS Clearance_Results(clearance_id INTEGER PRIMARY KEY AUTOINCREMENT, component_id_a TEXT, component_id_b TEXT,
  measured_clearance REAL, required_clearance REAL, clearance_status TEXT);
CREATE TABLE IF NOT EXISTS Engineering_Conflicts(conflict_id INTEGER PRIMARY KEY AUTOINCREMENT, component_id_a TEXT, component_id_b TEXT,
  conflict_type TEXT, severity TEXT, location TEXT, conflict_status TEXT);
CREATE TABLE IF NOT EXISTS Errors(error_id TEXT PRIMARY KEY, model_id TEXT, component_id TEXT, section_id TEXT, error_category TEXT,
  description TEXT, severity TEXT, correction_status TEXT, measured REAL, required REAL, standard TEXT, suggestion TEXT);
CREATE TABLE IF NOT EXISTS Model_Modifications(modification_id INTEGER PRIMARY KEY AUTOINCREMENT, model_id TEXT, component_id TEXT,
  previous_geometry_reference TEXT, modified_geometry_reference TEXT, modification_status TEXT, approved_by TEXT);
CREATE TABLE IF NOT EXISTS System_States(state_id INTEGER PRIMARY KEY AUTOINCREMENT, model_id TEXT, module_name TEXT,
  current_state TEXT, previous_state TEXT, timestamp REAL);
CREATE TABLE IF NOT EXISTS Model_Revisions(revision_id TEXT, project TEXT, revision_number INT, parent_revision_id TEXT, checksum TEXT, note TEXT, imported_at REAL);
CREATE TABLE IF NOT EXISTS Analysis_Runs(analysis_run_id INTEGER PRIMARY KEY AUTOINCREMENT, revision_id TEXT, rule_set_version TEXT, status TEXT, completed_at REAL);
CREATE TABLE IF NOT EXISTS Engineering_Rules(rule_id TEXT PRIMARY KEY, rule_name TEXT, discipline TEXT, check_type TEXT, jurisdiction TEXT, standard_name TEXT,
  edition TEXT, clause_reference TEXT, rule_version TEXT, validation_status TEXT, severity TEXT, thresholds TEXT, required_inputs TEXT, source_reference TEXT);
CREATE TABLE IF NOT EXISTS Proposed_Changes(change_id TEXT PRIMARY KEY, revision_id TEXT, proposed_by TEXT, affected_object_ids TEXT, change_description TEXT,
  before_state TEXT, proposed_state TEXT, impact_summary TEXT, approval_status TEXT, approved_by TEXT);
CREATE TABLE IF NOT EXISTS Audit_Events(event_id INTEGER, project TEXT, user_id TEXT, revision_id TEXT, event_type TEXT, event_data TEXT, timestamp REAL);
CREATE TABLE IF NOT EXISTS Standards(name TEXT, version TEXT, jurisdiction TEXT, discipline TEXT, method TEXT, status TEXT);
"""


class EngineeringDB:
    def __init__(self, path=":memory:"):
        self.con = sqlite3.connect(path)
        self.con.executescript(SCHEMA)

    def seed_standards(self, standards):
        self.con.execute("DELETE FROM Standards")
        self.con.executemany("INSERT INTO Standards VALUES(?,?,?,?,?,?)", [
            (s["name"], s["version"], s["jurisdiction"], s["discipline"], s["method"], s["status"]) for s in standards])
        self.con.commit()

    def save_run(self, result) -> str:
        """Persist an AnalysisResult (see analysis/engine.py). Returns the model_id."""
        c, mid = self.con, f"{result.model.name}:v{result.model.version}"
        for t in ("Spatial_Sections", "Components", "Section_Components", "Section_Neighbours", "Component_Connections",
                  "Engineering_Properties", "Analysis_Results", "Clearance_Results", "Engineering_Conflicts", "Errors", "System_States"):
            if t in ("Spatial_Sections", "Components", "Errors", "System_States"):
                c.execute(f"DELETE FROM {t} WHERE model_id=?", (mid,))
        c.execute("INSERT OR REPLACE INTO Models VALUES(?,?,?,?,?,?,?,?,?,?)", (
            mid, result.model.name, (result.model.source_path.rsplit(".", 1) + [""])[1], result.model.source_path,
            result.model.units, "READY_FOR_ANALYSIS", result.final_status, result.model.version,
            result.model.fingerprint(), time.time()))
        for q, s in result.matrix.sections.items():
            b = s.bounds
            c.execute("INSERT INTO Spatial_Sections VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (s.id, mid, *q, b.lo[0], b.hi[0], b.lo[1], b.hi[1], b.lo[2], b.hi[2], s.status, s.verification))
            for oid, n in s.fragments.items():
                c.execute("INSERT INTO Section_Components VALUES(?,?,?)", (s.id, oid, f"{oid}[{n} fragments]"))
            for nq, info in s.neighbours.items():
                c.execute("INSERT INTO Section_Neighbours VALUES(?,?,?,?)", (s.id, "M<%d,%d,%d>" % nq, "shared_component", "CONNECTED"))
        for cid, comp in result.components.items():
            cls = result.classification[cid]
            c.execute("INSERT INTO Components VALUES(?,?,?,?,?,?,?,?,?)", (
                cid, mid, cls["name"], cls["type"], cls["discipline"], comp.object_id, json.dumps([list(comp.bounds.lo), list(comp.bounds.hi)]),
                cls["confidence"], result.component_status.get(cid, comp.state)))
            for k, v in result.model.by_id()[comp.object_id].properties.items():
                c.execute("INSERT INTO Engineering_Properties(component_id,property_name,property_value,measurement_unit,source) VALUES(?,?,?,?,?)",
                          (cid, k, json.dumps(v), "", "model_metadata"))
        for g, ids in result.groups.items():
            for a, b in zip(ids, ids[1:]):
                c.execute("INSERT INTO Component_Connections(component_id_a,component_id_b,connection_type,connection_status) VALUES(?,?,?,?)",
                          (a, b, "declared_topology", "CONFIRMED"))
        for r in result.checks:
            c.execute("INSERT INTO Analysis_Results(component_id,section_id,discipline,calculation_type,calculated_value,required_value,verification_status,standard,message,rule_id,rule_version,rule_status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (r.component_id, r.section_id, r.discipline, r.name, r.calculated, r.required, r.status, r.standard, r.message, r.rule_id, r.rule_version, r.rule_status))
        for k in result.clearances:
            c.execute("INSERT INTO Clearance_Results(component_id_a,component_id_b,measured_clearance,required_clearance,clearance_status) VALUES(?,?,?,?,?)",
                      (k["a"], k["b"], k["measured_mm"], k["required_mm"], k["status"]))
        for k in result.conflicts:
            c.execute("INSERT INTO Engineering_Conflicts(component_id_a,component_id_b,conflict_type,severity,location,conflict_status) VALUES(?,?,?,?,?,?)",
                      (k["a"], k["b"], k["type"], k["severity"], k["section"], "OPEN"))
        for e in result.errors:
            c.execute("INSERT OR REPLACE INTO Errors VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
                e["id"], mid, ",".join(e["components"]), e["section"], e["category"], e["description"], e["severity"],
                e["state"], e["measured"], e["required"], e["standard"], e["suggestion"]))
        for h in result.state_history:
            c.execute("INSERT INTO System_States(model_id,module_name,current_state,previous_state,timestamp) VALUES(?,?,?,?,?)",
                      (mid, h["module"], h["current"], h["previous"], h["timestamp"]))
        c.commit()
        return mid

    def save_rules(self, registry):
        from dataclasses import asdict
        self.con.execute("DELETE FROM Engineering_Rules")
        for r in registry.rules.values():
            self.con.execute("INSERT INTO Engineering_Rules VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (r.rule_id, r.rule_name, r.discipline, r.check_type, r.jurisdiction, r.standard_name,
                             r.edition, r.clause_reference, r.version, r.validation_status, r.severity, json.dumps(r.thresholds), json.dumps(r.required_inputs), r.source_reference))
        self.con.commit()

    def save_store(self, store):
        """Persist revisions, proposed changes and the audit trail (plan 15.1)."""
        c = self.con
        for t in ("Model_Revisions", "Proposed_Changes", "Audit_Events", "Analysis_Runs"):
            c.execute(f"DELETE FROM {t}")
        for r in store.revisions.values():
            c.execute("INSERT INTO Model_Revisions VALUES(?,?,?,?,?,?,?)", (r.revision_id, store.name, r.number, r.parent_id, r.checksum, r.note, r.imported_at))
            if r.result is not None:
                c.execute("INSERT INTO Analysis_Runs(revision_id,rule_set_version,status,completed_at) VALUES(?,?,?,?)", (r.revision_id, store.engine.registry.rule_set_version(), r.result.final_status, r.imported_at))
        for h in store.changes.values():
            c.execute("INSERT INTO Proposed_Changes VALUES(?,?,?,?,?,?,?,?,?,?)", (h.change_id, h.revision_id, h.proposed_by, json.dumps(h.affected_object_ids), h.description,
                      json.dumps(h.before_state), json.dumps(h.proposed_state), json.dumps(h.impact_summary, default=str), h.approval_status, h.approved_by))
        for e in store.audit:
            c.execute("INSERT INTO Audit_Events VALUES(?,?,?,?,?,?,?)", (e["event_id"], e["project"], e["user"], e["revision"], e["event_type"], json.dumps(e["event_data"], default=str), e["timestamp"]))
        c.commit()

    def query(self, sql, params=()):
        cur = self.con.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
