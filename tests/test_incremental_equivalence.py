"""Regression: incremental re-analysis must give EXACTLY the same findings as a fresh full analysis of the same model.

HOW IT WORKS: builds the small benchmark building, changes one property / moves one object, and compares a digest of all
checks, clearances and errors between `Engine.analyse(new, previous=old)` and `Engine().analyse(new)`.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))

from benchmark import build, digest
from engineering_agent.analysis.engine import Engine


class IncrementalEquivalence(unittest.TestCase):
    def setUp(self):
        self.model = build(3, 3, 2)
        self.eng = Engine(); self.base = self.eng.analyse(self.model)

    def _same(self, changed):
        inc = self.eng.analyse(changed, previous=self.base)
        fresh = Engine().analyse(changed)
        self.assertEqual(digest(inc), digest(fresh))
        self.assertEqual(len(inc.checks), len(fresh.checks))            # no duplicated / stale checks

    def test_property_change(self):
        m = self.model.clone(); m.by_id()["C0_0_0"].properties["axial_load_kN"] = 900; self._same(m)

    def test_translation(self):
        from engineering_agent.core.geometry import AABB, BoxShape
        m = self.model.clone(); o = m.by_id()["C1_1_0"]; b = o.shape.box
        o.shape = BoxShape(AABB(tuple(v + d for v, d in zip(b.lo, (0, 0, 40))), tuple(v + d for v, d in zip(b.hi, (0, 0, 40))))); self._same(m)

    def test_connection_change_triggers_global_checks(self):
        m = self.model.clone(); m.by_id()["BX0_0_0"].connects_to = []; self._same(m)      # load path of that beam must be re-evaluated


if __name__ == "__main__":
    unittest.main()
