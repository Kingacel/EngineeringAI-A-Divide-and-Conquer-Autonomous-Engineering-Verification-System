"""Tests for the engineering_agent package (stdlib unittest, no network).

HOW IT WORKS: each test class targets one spec section - geometry, segmentation/scanning,
discipline maths (hand-checked values), engine verdicts, corrections/revalidation, DB, agent.
"""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engineering_agent.agent.agent import EngineeringAgent
from engineering_agent.agent.tools import Session
from engineering_agent.analysis.engine import Engine
from engineering_agent.core import states as S
from engineering_agent.core.geometry import AABB, BoxShape, PipeShape, signed_distance
from engineering_agent.core.model import CadModel, CadObject, export_ifc, import_model, model_to_dict
from engineering_agent.data.database import EngineeringDB
from engineering_agent.disciplines import civil, electrical, machine_design, mechanical, structural
from engineering_agent.examples import demo_model
from engineering_agent.spatial.matrix import segment_model
from engineering_agent.spatial.scan import scan_and_merge


class GeometryTests(unittest.TestCase):
    def test_signed_distance(self):
        a = BoxShape(AABB((0, 0, 0), (100, 100, 100)))
        self.assertEqual(signed_distance(a, BoxShape(AABB((150, 0, 0), (250, 100, 100)))), 50)
        self.assertEqual(signed_distance(a, BoxShape(AABB((100, 0, 0), (200, 100, 100)))), 0)
        self.assertLess(signed_distance(a, BoxShape(AABB((50, 50, 50), (150, 150, 150)))), 0)
        pipe = PipeShape([(0, 50, 200), (300, 50, 200)], 20)
        self.assertAlmostEqual(signed_distance(a, pipe), 80)
        self.assertAlmostEqual(signed_distance(pipe, PipeShape([(0, 50, 230), (300, 50, 230)], 20)), -10)


class SpatialTests(unittest.TestCase):
    def test_component_spans_sections_and_proximity_does_not_connect(self):
        m = CadModel("t", [
            CadObject("B", "b", "beam", shape=BoxShape(AABB((0, 0, 0), (3500, 100, 100)))),
            CadObject("X", "x", "column", shape=BoxShape(AABB((0, 120, 0), (100, 220, 100))))])
        mx = segment_model(m, 1000)
        scan = scan_and_merge(m, mx)
        self.assertEqual(len(scan.components["B"].sections), 4)          # merged across 4 sections
        self.assertNotEqual(scan.components["B"].group_id, scan.components["X"].group_id)   # close but NOT connected
        self.assertIn(frozenset(("B", "X")), scan.candidate_pairs)       # but still a clearance candidate

    def test_declared_topology_groups(self):
        m = demo_model(); scan = scan_and_merge(m, segment_model(m, 1000))
        self.assertEqual(scan.components["B1"].group_id, scan.components["C1"].group_id)

    def test_26_neighbours_interior(self):
        m = CadModel("t", [CadObject("A", "a", "beam", shape=BoxShape(AABB((0, 0, 0), (3000, 3000, 3000))))])
        mx = segment_model(m, 1000)
        self.assertEqual(len(mx.neighbours_of((1, 1, 1))), 26)
        self.assertEqual(len(mx.neighbours_of((0, 0, 0))), 7)            # corner section


class DisciplineMathTests(unittest.TestCase):
    def test_beam_hand_calc(self):
        M, V, d = structural.beam_udl(20, 6, 200000, 2e8)
        self.assertAlmostEqual(M, 90); self.assertAlmostEqual(V, 60); self.assertAlmostEqual(d, 8.4375, places=3)

    def test_load_combo_and_snow(self):
        w, name, _ = structural.load_combinations(5, 3, 2)
        self.assertAlmostEqual(w, 12.2); self.assertEqual(name, "1.2D+1.6S+L")
        self.assertAlmostEqual(structural.snow_flat_roof(30), 21.0)
        dr = structural.snow_drift(30, 100)
        self.assertAlmostEqual(dr["gamma_pcf"], 17.9); self.assertGreater(dr["hd_ft"], 0)

    def test_voltage_drop_hand_calc(self):
        R = electrical.conductor_resistance_ohm_per_km(35, "Cu", 70)
        self.assertAlmostEqual(R, 17.241 * (1 + 0.00393 * 50) / 35, places=3)
        dv, pct = electrical.voltage_drop(88.21, 120, 35, 400, 3, 0.9)
        self.assertAlmostEqual(dv, 10.36, places=1)

    def test_hydraulics_and_lcc(self):
        v, dp, Re = mechanical.pipe_pressure_drop(0.05, 0.15, 100)
        self.assertAlmostEqual(v, 2.829, places=2); self.assertGreater(dp, 0)
        self.assertAlmostEqual(mechanical.required_flow_L_s(1000, 5.5), 43.58, places=1)
        pv = mechanical.life_cycle_cost(100, {"e": 10}, years=2, discount=0.0)
        self.assertAlmostEqual(pv["total_pv"], 120)

    def test_shaft_bearing_and_civil(self):
        vm, s, t = machine_design.shaft_von_mises(50, 500, 800)
        self.assertGreater(vm, s)
        h, L10 = machine_design.bearing_life_hours(30, 10, 1500)
        self.assertAlmostEqual(L10, 27.0)
        self.assertAlmostEqual(civil.manning_full_pipe_Q(0.3, 0.01), 0.3 ** 2 * math.pi / 4 * (0.075 ** (2 / 3)) * 0.1 / 0.013)
        self.assertEqual(civil.polygon_distance([(0, 0), (1, 0), (1, 1), (0, 1)], [(3, 0), (4, 0), (4, 1), (3, 1)]), 2.0)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = Engine(); self.model = demo_model(); self.res = self.engine.analyse(self.model)

    def test_clash_and_violations_found_with_sections(self):
        st = {(k["a"], k["b"]): k["status"] for k in self.res.clearances}
        self.assertEqual(st[("B1", "D1")], S.GEOMETRIC_CLASH)
        self.assertEqual(st[("C1", "D1")], S.CLEARANCE_VIOLATION)
        self.assertEqual(st[("PU1", "SB1")], S.CLEARANCE_VIOLATION)     # maintenance envelope
        self.assertEqual(self.res.final_status, S.MODEL_FAILED_VERIFICATION)
        self.assertIn("COMPONENT_FAILED", self.res.component_status.values())
        self.assertTrue(self.res.failed_sections["D1"])                  # exact failing section identified

    def test_connected_assembly_not_clash(self):
        pairs = {(k["a"], k["b"]) for k in self.res.clearances}
        self.assertNotIn(("B1", "C1"), pairs)

    def test_missing_data_not_invented(self):
        m = CadModel("t", [CadObject("B", "b", "beam", material="steel_A992", shape=BoxShape(AABB((0, 0, 0), (6000, 200, 400))))])
        r = Engine().analyse(m)
        self.assertEqual(r.checks[0].status, S.DATA_MISSING); self.assertEqual(r.final_status, S.MODEL_INCOMPLETE)

    def test_illustrative_data_never_verified(self):
        m = CadModel("t", [CadObject("B", "b", "beam", material="steel_A992", shape=BoxShape(AABB((0, 0, 0), (6000, 200, 400))),
                                     properties={"w_dead_kN_m": 5, "Ix_mm4": 5e8, "Zx_mm3": 3e6, "Aw_mm2": 3000, "A_mm2": 9000}, connects_to=["W"]),
                           CadObject("W", "w", "column", material="steel_A992", shape=BoxShape(AABB((0, 0, 0), (300, 300, 400))), properties={"axial_load_kN": 50})])
        r = Engine().analyse(m)                                          # deflection limit defaulted -> REVIEW_REQUIRED
        self.assertEqual(r.final_status, S.MODEL_REQUIRES_REVIEW)

    def test_unclassified(self):
        m = CadModel("t", [CadObject("Z", "mystery", "generic", shape=BoxShape(AABB((0, 0, 0), (100, 100, 100))))])
        r = Engine().analyse(m); self.assertEqual(r.classification["Z"]["discipline"], "UNCLASSIFIED")
        self.assertEqual(r.final_status, S.MODEL_REQUIRES_REVIEW)

    def test_modification_needs_approval_and_preserves_original(self):
        with self.assertRaises(PermissionError):
            self.engine.apply_modification(self.model, "D1", translate=(0, 0, -300))
        before = json.dumps(model_to_dict(self.model), sort_keys=True)
        new, rec = self.engine.apply_modification(self.model, "D1", translate=(0, 0, -500), approved_by="J. Engineer")
        self.assertEqual(before, json.dumps(model_to_dict(self.model), sort_keys=True))     # original untouched
        res, diff = self.engine.revalidate(self.res, new)
        self.assertIn("pair:B1:D1", diff["resolved"])                    # clash resolved
        self.assertEqual(res.reused["objects_reused"] + len(res.reused["changed_objects"]), 7)  # incremental reuse
        self.assertEqual(new.version, 2)

    def test_whole_model_reuse(self):
        again = self.engine.analyse(self.model, previous=self.res)
        self.assertTrue(again.reused.get("whole_model"))

    def test_database_roundtrip(self):
        db = EngineeringDB(); mid = db.save_run(self.res)
        self.assertEqual(len(db.query("SELECT * FROM Components WHERE model_id=?", (mid,))), 7)
        self.assertGreater(len(db.query("SELECT * FROM Errors")), 0)
        self.assertEqual(db.query("SELECT COUNT(*) n FROM Engineering_Conflicts WHERE conflict_type='HARD_CLASH'")[0]["n"], 1)


class ImportTests(unittest.TestCase):
    def test_states(self):
        self.assertEqual(import_model(None)[1], S.IMPORT_FAILED)
        self.assertEqual(import_model("/nonexistent.step")[1], S.IMPORT_FAILED)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.step"; p.write_text("x"); self.assertEqual(import_model(p)[1], S.UNSUPPORTED_FORMAT)
            j = Path(d) / "m.json"; data = model_to_dict(demo_model()); data["units"] = ""; j.write_text(json.dumps(data))
            self.assertEqual(import_model(j)[1], S.UNIT_CONFIRMATION_REQUIRED)
            self.assertEqual(import_model(j, unit="mm")[1], S.READY_FOR_ANALYSIS)

    def test_ifc_roundtrip_and_obj(self):
        with tempfile.TemporaryDirectory() as d:
            p = export_ifc(demo_model(), Path(d) / "x.ifc"); model, state, _ = import_model(p)
            self.assertEqual(state, S.READY_FOR_ANALYSIS)
            ids = {o.id for o in model.objects}; self.assertIn("B1", ids)
            o = Path(d) / "c.obj"; o.write_text("o cube\nv 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf 1 2 3 4\n")
            self.assertEqual(import_model(o)[1], S.UNIT_CONFIRMATION_REQUIRED)
            self.assertEqual(import_model(o, unit="m")[0].objects[0].aabb().hi[0], 1000.0)


class AgentTests(unittest.TestCase):
    def test_offline_agent_and_tools(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.json"; p.write_text(json.dumps(model_to_dict(demo_model())))
            ag = EngineeringAgent(Session(out_dir=Path(d)))
            ag.llm.base = ""                                              # force offline mode
            out = ag.run("Check clashes in this plant room", [str(p)])
            self.assertEqual(out["mode"], "offline"); self.assertIn("MODEL_FAILED_VERIFICATION", out["answer"])
            self.assertTrue((Path(d) / "engineering_report.md").exists())
            rows = json.loads(ag.call_tool("size_cables", {"feeders": [{"id": "F1", "kW": 55, "length_m": 120}]}))["rows"]
            self.assertEqual(rows[0]["mm2"], 35)
            self.assertIn("error", json.loads(ag.call_tool("query_database", {"sql": "DROP TABLE Errors"})))
            self.assertIn("error", json.loads(ag.call_tool("apply_change", {"change_id": "CH999"})))

    def test_llm_loop_with_scripted_model(self):
        """The function-calling loop executes tool calls and stops on a plain answer."""
        script = iter([
            {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "function": {"name": "snow_loads", "arguments": json.dumps({"ground_snow_psf": 30, "upwind_fetch_ft": 100})}}]},
            {"role": "assistant", "content": "Drift computed."}])
        ag = EngineeringAgent(Session(out_dir=Path(tempfile.mkdtemp())))
        ag.llm.base = "http://scripted"; ag.llm.chat = lambda msgs, tools=None, temperature=0.0: next(script)
        out = ag.run("Roof deck snow drift check")
        self.assertEqual(out["mode"], "llm"); self.assertEqual(out["answer"], "Drift computed.")
        self.assertEqual(ag.trace[0]["tool"], "snow_loads")

    def test_playbook_detection(self):
        from engineering_agent.agent.playbooks import detect_playbook
        self.assertEqual(detect_playbook("size LV cables 32 feeders voltage drop")[0], "electrical_cable_sizing")
        self.assertEqual(detect_playbook("cooling tower 25-year life cycle cost")[0], "mechanical_cooling_lcc")


class HarnessTests(unittest.TestCase):
    def test_anthropic_adapter_shapes(self):
        from engineering_agent.agent.llm import LLMClient
        import urllib.request, io
        c = LLMClient(); c.anthropic_base = "http://x"; c.base = ""
        sent = {}
        class R(io.BytesIO):
            def __enter__(s): return s
            def __exit__(s, *a): pass
        def fake(req, timeout=0):
            sent.update(json.loads(req.data)); return R(json.dumps({"content": [{"type": "tool_use", "id": "t1", "name": "x", "input": {"a": 1}}], "usage": {}}).encode())
        orig = urllib.request.urlopen; urllib.request.urlopen = fake
        try:
            m = c.chat([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], [{"type": "function", "function": {"name": "x", "description": "d", "parameters": {"type": "object"}}}])
        finally:
            urllib.request.urlopen = orig
        self.assertEqual(m["tool_calls"][0]["function"]["name"], "x"); self.assertEqual(sent["system"], "s"); self.assertIn("input_schema", sent["tools"][0])


if __name__ == "__main__":
    unittest.main()
