"""Tests for the AEC-Verify AI plan features (rule engine, 27-cell scan, global checks, revisions, AI controls, API, viewer).

HOW IT WORKS: each class maps to a plan section; edge cases come from plan 21.4 (boundary objects,
objects spanning cells, intentional intersections, radius > one cell, missing inputs never PASS).
"""
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engineering_agent.agent import ai_assist
from engineering_agent.agent.agent import EngineeringAgent
from engineering_agent.agent.tools import Session
from engineering_agent.analysis.engine import Engine
from engineering_agent.api.server import Service, make_handler
from engineering_agent.core import states as S
from engineering_agent.core.geometry import AABB, BoxShape, PipeShape
from engineering_agent.core.model import CadModel, CadObject, model_to_dict
from engineering_agent.corrections.revisions import ProjectStore
from engineering_agent.data.database import EngineeringDB
from engineering_agent.examples import demo_model
from engineering_agent.rules.registry import Rule, RuleRegistry
from engineering_agent.spatial.matrix import segment_model
from engineering_agent.viewer import export_viewer

PACK = ROOT / "examples" / "sample_rules" / "sample_rule_pack.json"
B = lambda lo, hi: BoxShape(AABB(lo, hi))


class StateTests(unittest.TestCase):
    def test_seven_states_only(self):
        self.assertEqual(set(S.RESULT_STATES), {"PASS", "FAIL", "WARNING", "NOT_APPLICABLE", "INCOMPLETE", "REVIEW_REQUIRED", "ERROR"})

    def test_check_that_crashes_is_error_not_pass(self):
        from engineering_agent.analysis import engine as eng
        class Boom:
            discipline = "STRUCTURAL"
            def analyse(self, o, ref): raise RuntimeError("boom")
        old = eng.MODULES["STRUCTURAL"]; eng.MODULES["STRUCTURAL"] = Boom()
        try:
            r = Engine().analyse(CadModel("t", [CadObject("B", "b", "beam", shape=B((0, 0, 0), (1000, 100, 100)))]))
        finally:
            eng.MODULES["STRUCTURAL"] = old
        self.assertTrue(any(c.status == S.ERROR for c in r.checks)); self.assertEqual(r.final_status, S.MODEL_ANALYSIS_FAILED)


class RuleTests(unittest.TestCase):
    def setUp(self):
        self.reg = RuleRegistry(); self.reg.load_pack(PACK)
        self.beam = CadObject("B", "b", "beam", shape=B((0, 0, 0), (1, 1, 1)), properties={"span_mm": 15000})

    def test_fail_pass_incomplete_draft_retired(self):
        r = self.reg.rules["PRJ-STR-001"]
        self.assertEqual(self.reg.execute_threshold(r, self.beam)[0], S.FAIL)
        self.beam.properties["span_mm"] = 8000; self.assertEqual(self.reg.execute_threshold(r, self.beam)[0], S.PASS)
        del self.beam.properties["span_mm"]; self.assertEqual(self.reg.execute_threshold(r, self.beam)[0], S.INCOMPLETE)
        pipe = CadObject("P", "p", "pipe", shape=B((0, 0, 0), (1, 1, 1)), properties={"velocity_m_s": 1.0})
        self.assertEqual(self.reg.execute_threshold(self.reg.rules["PRJ-MEC-001"], pipe)[0], S.REVIEW_REQUIRED)   # draft never PASS
        self.reg.rules["PRJ-MEC-001"].validation_status = "retired"
        self.assertEqual(self.reg.execute_threshold(self.reg.rules["PRJ-MEC-001"], pipe)[0], S.NOT_APPLICABLE)

    def test_unknown_field_rejected_and_version_changes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.json"; p.write_text(json.dumps({"rules": [{"rule_id": "X", "rule_name": "x", "discipline": "ALL", "check_type": "clearance", "typo_field": 1}]}))
            with self.assertRaises(ValueError):
                RuleRegistry().load_pack(p)
        v1 = self.reg.rule_set_version(); self.reg.rules["PRJ-STR-001"].version = "2"
        self.assertNotEqual(v1, self.reg.rule_set_version())

    def test_rule_pack_runs_in_engine_with_traceability(self):
        eng = Engine(); eng.load_rule_pack(PACK)
        m = CadModel("t", [CadObject("B", "b", "beam", material="steel_A992", shape=B((0, 0, 0), (15000, 200, 400)),
                                     properties={"span_mm": 15000, "w_dead_kN_m": 1})])
        r = eng.analyse(m)
        hit = [c for c in r.checks if c.rule_id == "PRJ-STR-001"][0]
        self.assertEqual((hit.status, hit.rule_version, hit.rule_status), (S.FAIL, "1", "approved"))

    def test_project_clearance_rule_overrides_default(self):
        eng = Engine(); eng.load_rule_pack(PACK)           # duct/cable_tray 100 mm, approved
        m = CadModel("t", [CadObject("D", "d", "duct", shape=PipeShape([(0, 0, 0), (3000, 0, 0)], 100)),
                           CadObject("T", "t", "cable_tray", shape=B((0, 250, -50), (3000, 450, 50)))])
        k = eng.analyse(m).clearances[0]                       # duct edge y=100, tray y=250 -> 150 mm gap
        self.assertEqual((k["rule_id"], k["required_mm"], k["rule_status"], k["status"]), ("PRJ-CLR-001", 100.0, "approved", S.CLEARANCE_VALID))
        m.objects[1] = CadObject("T", "t", "cable_tray", shape=B((0, 150, -50), (3000, 350, 50)))      # now only 50 mm
        k2 = eng.analyse(m).clearances[0]
        self.assertEqual((k2["status"], k2["deficiency_mm"]), (S.CLEARANCE_VIOLATION, 50.0))


class ScanTests(unittest.TestCase):
    def test_boundary_and_dedup_and_radius(self):
        m = CadModel("t", [CadObject("L", "long", "beam", shape=B((0, 0, 0), (5000, 200, 200))), CadObject("S", "s", "column", shape=B((4900, 0, 0), (5000, 100, 100)))])
        mx = segment_model(m, 1000)
        scan = mx.scan_neighbourhood((0, 0, 0))
        self.assertEqual(scan["cells_in_block"], 27); self.assertEqual(scan["cells_inside_project"], 2)      # model edge: only the cell itself + 1 neighbour exist (<27)
        self.assertEqual(scan["candidate_ids"].count("L"), 1)                                                # deduplicated across cells
        self.assertNotIn("S", scan["candidate_ids"])                                                          # 27-cell scan is local
        self.assertEqual(mx.cells_for_radius(2500), 3)                                                        # clearance > one cell -> wider block
        self.assertIn("S", mx.scan_neighbourhood((0, 0, 0), 5000)["candidate_ids"])

    def test_object_on_cell_boundary(self):
        m = CadModel("t", [CadObject("A", "a", "beam", shape=B((0, 0, 0), (1000, 100, 100))), CadObject("Z", "z", "beam", shape=B((5000, 0, 0), (6000, 100, 100)))])
        mx = segment_model(m, 1000)
        self.assertIn((1, 0, 0), mx.sections.keys())       # upper face exactly on the boundary still indexed (not silently omitted)

    def test_bounding_boxes_overlap_but_geometry_does_not_clash(self):
        pipe = CadObject("P", "p", "pipe", shape=PipeShape([(0, 0, 0), (3000, 3000, 0)], 20))        # diagonal pipe, big bbox
        box = CadObject("X", "x", "beam", shape=B((2000, 0, 0), (3000, 500, 100)))
        r = Engine().analyse(CadModel("t", [pipe, box]))
        k = r.clearances[0]; self.assertNotEqual(k["status"], S.GEOMETRIC_CLASH)

    def test_intentional_intersection_not_flagged(self):
        d = CadObject("D", "d", "duct", shape=PipeShape([(0, 50, 50), (3000, 50, 50)], 40), properties={"approved_intersections": ["B"]})
        b = CadObject("B", "b", "beam", shape=B((1000, 0, 0), (1200, 100, 100)))
        r = Engine().analyse(CadModel("t", [d, b]))
        self.assertEqual(r.clearances[0]["status"], S.INTENTIONAL_INTERSECTION); self.assertEqual(r.conflicts, [])


class GlobalTests(unittest.TestCase):
    def test_disconnected_and_undeclared_systems(self):
        mk = lambda i, x, c=(): CadObject(i, i, "pipe", shape=PipeShape([(x, 0, 2000), (x + 900, 0, 2000)], 30), properties={"system_id": "CHW"}, connects_to=list(c))
        bad = Engine().analyse(CadModel("t", [mk("P1", 0, ["P2"]), mk("P2", 900), mk("P3", 3000)]))
        g = [c for c in bad.checks if c.name == "system_connectivity"][0]; self.assertEqual(g.status, S.FAIL)
        none = Engine().analyse(CadModel("t", [mk("P1", 0), mk("P2", 900)]))
        self.assertEqual([c for c in none.checks if c.name == "system_connectivity"][0].status, S.INCOMPLETE)
        ok = Engine().analyse(CadModel("t", [mk("P1", 0, ["P2"]), mk("P2", 900)]))
        self.assertEqual([c for c in ok.checks if c.name == "system_connectivity"][0].status, S.PASS)

    def test_load_path(self):
        col = lambda i, z: CadObject(i, i, "column", material="steel_A992", shape=B((0, 0, z), (300, 300, z + 3000)), properties={"axial_load_kN": 100})
        r = Engine().analyse(CadModel("t", [col("C1", 0), col("C2", 9000)]))
        lp = {c.component_id: c.status for c in r.checks if c.name == "load_path"}
        self.assertEqual(lp["C1"], S.REVIEW_REQUIRED); self.assertEqual(lp["C2"], S.FAIL)    # floating column = interrupted load path

    def test_cumulative_voltage_drop(self):
        cab = lambda i, up=None: CadObject(i, i, "cable", shape=PipeShape([(0, 0, 0), (100000, 0, 0)], 10),
                                           properties={"load_kW": 20, "voltage_V": 400, "size_mm2": 25, "length_m": 100, "upstream_id": up, "max_total_vd_pct": 2.0} if up else
                                           {"load_kW": 20, "voltage_V": 400, "size_mm2": 25, "length_m": 100})
        r = Engine().analyse(CadModel("t", [cab("F1"), cab("F2", "F1")]))
        loc = [c for c in r.checks if c.name == "voltage_drop"]; tot = [c for c in r.checks if c.name == "cumulative_voltage_drop"][0]
        self.assertAlmostEqual(tot.calculated, sum(c.calculated for c in loc), places=6)
        self.assertEqual(tot.status, S.FAIL)       # each feeder ~1.1 % (< default 3 % local limit); together 2.15 % > 2 % overall limit


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.st = ProjectStore("demo"); self.st.add_revision(demo_model()); self.st.analyse()

    def test_workflow_and_safety_levels(self):
        ch = self.st.propose_change([{"object_id": "D1", "translate": [0, 0, -500]}], "lower duct")
        self.assertIn("pair:B1:D1", ch.impact_summary["resolved"]); self.assertEqual(ch.approval_status, "PROPOSED")
        with self.assertRaises(PermissionError): self.st.approve(ch.change_id, "x", "engineer")          # level 1 = recommend only
        self.st.set_safety_level(2)
        with self.assertRaises(PermissionError): self.st.approve(ch.change_id, "x", "intern")            # unauthorised role
        with self.assertRaises(PermissionError): self.st.apply(ch.change_id)                              # not approved yet
        self.st.approve(ch.change_id, "alice", "engineer"); rev = self.st.apply(ch.change_id)
        self.assertEqual((rev.parent_id, rev.number), ("R1", 2))
        self.assertEqual(self.st.revisions["R1"].result.summary["geometric_clashes"], 1)                  # previous revision preserved
        self.assertEqual(rev.result.summary["geometric_clashes"], 0)
        rb = self.st.rollback("R1"); self.assertEqual(rb.result.summary["geometric_clashes"], 1); self.assertEqual(len(self.st.revisions), 3)
        self.assertTrue({"change_proposed", "change_approved", "change_applied", "rollback"} <= {e["event_type"] for e in self.st.audit})

    def test_proposal_cannot_touch_unknown_object_and_level4_missing(self):
        with self.assertRaises(KeyError): self.st.propose_change([{"object_id": "NOPE", "translate": [0, 0, 1]}])
        with self.assertRaises(ValueError): self.st.set_safety_level(4)

    def test_bounded_automation_rules(self):
        small = self.st.propose_change([{"object_id": "P1", "translate": [0, 0, 50]}], "nudge pipe")          # mechanical, <=100 mm, no new findings
        self.assertTrue(small.auto_eligible)
        with self.assertRaises(PermissionError): self.st.auto_apply(small.change_id)                          # needs level 3
        self.st.set_safety_level(3); self.assertEqual(self.st.auto_apply(small.change_id).parent_id, "R1")
        beam = self.st.propose_change([{"object_id": "B1", "translate": [0, 0, 50]}], "move beam")
        self.assertFalse(beam.auto_eligible)                                                                    # structural never auto

    def test_db_persistence(self):
        self.st.propose_change([{"object_id": "D1", "translate": [0, 0, -500]}], "x"); db = EngineeringDB(); db.save_store(self.st); db.save_run(self.st.current.result)
        self.assertEqual(len(db.query("SELECT * FROM Proposed_Changes")), 1); self.assertGreater(len(db.query("SELECT * FROM Audit_Events")), 2)


class AiControlTests(unittest.TestCase):
    def test_schema_validation(self):
        good = {"object_id": "B1", "suggested_type": "beam", "confidence": 0.9, "evidence": ["layer S-BEAM"], "provenance": "explicit"}
        self.assertEqual(ai_assist.validate("classification_suggestion", good), good)
        for bad in ({**good, "confidence": 2}, {**good, "evidence": []}, {**good, "suggested_type": "unobtainium"}, {**good, "extra": 1}):
            with self.assertRaises(ai_assist.ValidationError): ai_assist.validate("classification_suggestion", bad)

    def test_low_confidence_goes_to_review_and_nothing_applies_without_human(self):
        m = demo_model(); q = ai_assist.ReviewQueue()
        item = q.submit_classification(m, {"object_id": "D1", "suggested_type": "pipe", "confidence": 0.5, "evidence": ["round shape"], "provenance": "ai_estimated"})
        self.assertEqual(item["status"], "REVIEW_REQUIRED"); self.assertEqual(m.by_id()["D1"].obj_type, "duct")
        with self.assertRaises(ai_assist.ValidationError):
            q.submit_classification(m, {"object_id": "GHOST", "suggested_type": "pipe", "confidence": 0.99, "evidence": ["x"], "provenance": "explicit"})
        q.confirm(item["id"], m, "alice"); self.assertEqual(m.by_id()["D1"].obj_type, "pipe")

    def test_ai_estimated_dimension_makes_check_review_required_and_missing_is_incomplete(self):
        def beam(prov):
            return CadModel("t", [CadObject("B", "b", "beam", material="steel_A992", shape=B((0, 0, 0), (6000, 200, 400)), connects_to=["C"],
                                            properties={"w_dead_kN_m": 5, "Ix_mm4": 5e8, "Zx_mm3": 3e6, "Aw_mm2": 3000, "A_mm2": 9000, "span_mm": 6000, "deflection_limit_ratio": 360, "_provenance": prov}),
                             CadObject("C", "c", "column", material="steel_A992", shape=B((0, 0, -3000), (300, 300, 0)), properties={"axial_load_kN": 50, "K_factor": 1.0, "r_mm": 80, "A_mm2": 9000}, connects_to=["B"])])
        explicit = [c for c in Engine().analyse(beam({})).checks if c.component_id == "B" and c.name == "bending"][0]
        est = [c for c in Engine().analyse(beam({"w_dead_kN_m": "ai_estimated"})).checks if c.component_id == "B" and c.name == "bending"][0]
        self.assertEqual(est.status, S.REVIEW_REQUIRED); self.assertIn("ai estimated", " ".join(est.assumptions))
        miss = Engine().analyse(beam({"w_dead_kN_m": "missing"})).checks
        self.assertEqual([c for c in miss if c.component_id == "B"][0].status, S.INCOMPLETE)

    def test_agent_cannot_self_approve(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.json"; p.write_text(json.dumps(model_to_dict(demo_model())))
            ag = EngineeringAgent(Session(out_dir=Path(d), human_token="s3cret")); ag.llm.base = ""; ag.llm.anthropic_base = ""
            ag.call_tool("import_model", {"path": str(p)}); ag.call_tool("analyse_model", {})
            ch = json.loads(ag.call_tool("propose_change", {"operations": [{"object_id": "D1", "translate": [0, 0, -500]}], "description": "x"}))
            self.assertEqual(ch["status"], "PROPOSED")
            self.assertIn("error", json.loads(ag.call_tool("approve_change", {"change_id": ch["change_id"], "user": "bot", "role": "engineer"})))
            self.assertIn("error", json.loads(ag.call_tool("approve_change", {"change_id": ch["change_id"], "user": "bot", "role": "engineer", "approver_token": "guess"})))
            self.assertIn("error", json.loads(ag.call_tool("apply_change", {"change_id": ch["change_id"]})))
            ag.sess.store.set_safety_level(2)                               # only a human can do this (not an agent tool)
            self.assertNotIn("set_safety_level", ag.tools)
            ok = json.loads(ag.call_tool("approve_change", {"change_id": ch["change_id"], "user": "alice", "role": "engineer", "approver_token": "s3cret"}))
            self.assertEqual(ok["status"], "APPROVED")
            self.assertEqual(json.loads(ag.call_tool("apply_change", {"change_id": ch["change_id"]}))["new_revision"], "R2")
            self.assertTrue(json.loads(ag.call_tool("explain_issue", {"error_id": ag.sess.result.errors[0]["id"]}))["evidence"] is not None if ag.sess.result.errors else True)
            self.assertGreater(len(json.loads(ag.call_tool("audit_log", {}))), 4)
            self.assertIn("candidate_ids", json.loads(ag.call_tool("scan_cell", {"q1": 3, "q2": 0, "q3": 4})))


class ApiAndViewerTests(unittest.TestCase):
    def test_api_flow_auth_and_roles(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Service(), {"t-eng": ("alice", "engineer"), "t-view": ("bob", "viewer")}))
        threading.Thread(target=srv.serve_forever, daemon=True).start(); port = srv.server_address[1]
        def call(m, path, body=None, tok="t-eng"):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode() if body is not None else None, {"Authorization": "Bearer " + tok}, method=m)
            try:
                with urllib.request.urlopen(req) as r: return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e: return e.code, json.loads(e.read())
        try:
            self.assertEqual(call("GET", "/api/projects/P1", tok="nope")[0], 401)
            call("POST", "/api/projects", {"project_name": "demo"})
            s, u = call("POST", "/api/projects/P1/models", {"model": model_to_dict(demo_model())}); self.assertEqual(s, 200)
            rev = u["revision_id"]
            self.assertEqual(call("POST", "/api/projects/P1/models", {"model": {"units": "", "objects": []}})[0], 422)
            self.assertEqual(call("POST", "/api/analysis-runs", {"revision_id": rev})[1]["final_status"], S.MODEL_FAILED_VERIFICATION)
            self.assertIn("B1", call("POST", f"/api/cells/{rev}@3,0,4/scan", {})[1]["candidate_ids"])
            s, ch = call("POST", "/api/changes", {"revision_id": rev, "operations": [{"object_id": "D1", "translate": [0, 0, -500]}]}); self.assertEqual(s, 200)
            self.assertEqual(call("POST", f"/api/changes/{ch['change_id']}/approve", {})[0], 403)     # level 1
            self.assertEqual(call("POST", "/api/reports", {"revision_id": rev})[1]["format"], "markdown")
            self.assertEqual(call("GET", "/api/models/P9.R1")[0], 404)
        finally:
            srv.shutdown()

    def test_viewer_exports_valid_page(self):
        r = Engine().analyse(demo_model())
        with tempfile.TemporaryDirectory() as d:
            html = export_viewer(r, Path(d) / "v.html").read_text()
        self.assertIn("GEOMETRIC_CLASH", html); self.assertIn("neighbour radius".lower(), html.lower()); self.assertNotIn("http://", html.replace("http://www.w3.org", ""))


if __name__ == "__main__":
    unittest.main()
