"""Performance benchmark for the engineering core on small / medium / large synthetic buildings.

HOW IT WORKS: generates a deterministic steel-frame building (columns, beams, ducts, pipes, cables, equipment) with a
fixed seed, times (1) full analysis, (2) re-analysis of the unchanged model, (3) re-analysis after moving ONE object
(incremental) and records result digests so optimisations can be proven to leave findings unchanged.
Usage: python scripts/benchmark.py [--out reports/perf_before.json]
"""
import hashlib
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engineering_agent.analysis.engine import Engine
from engineering_agent.core.geometry import AABB, BoxShape, PipeShape
from engineering_agent.core.model import CadModel, CadObject

SIZES = {"small": (3, 3, 2), "medium": (10, 10, 4), "large": (20, 20, 6)}


def build(nx, ny, nz, seed=7):
    rnd, objs, bay, h = random.Random(seed), [], 6000, 3500
    for k in range(nz):
        for i in range(nx):
            for j in range(ny):
                x, y, z = i * bay, j * bay, k * h
                objs.append(CadObject(f"C{i}_{j}_{k}", "col", "column", material="steel_A992", shape=BoxShape(AABB((x, y, z), (x + 400, y + 400, z + h))), properties={"axial_load_kN": 800}))
                if i < nx - 1:
                    objs.append(CadObject(f"BX{i}_{j}_{k}", "beam", "beam", material="steel_A992", shape=BoxShape(AABB((x, y, z + h - 450), (x + bay, y + 250, z + h))),
                                          properties={"w_dead_kN_m": 12, "w_live_kN_m": 8}, connects_to=[f"C{i}_{j}_{k}", f"C{i+1}_{j}_{k}"]))
                if rnd.random() < 0.5 and i < nx - 1:
                    zz = z + h - 300 - rnd.choice([0, 100, 400])
                    objs.append(CadObject(f"D{i}_{j}_{k}", "duct", "duct", shape=PipeShape([(x + 500, y + 125, zz), (x + bay - 500, y + 125, zz)], 200)))
                if rnd.random() < 0.5 and j < ny - 1:
                    objs.append(CadObject(f"P{i}_{j}_{k}", "pipe", "pipe", shape=PipeShape([(x + 200, y + 600, z + 2500), (x + 200, y + bay - 600, z + 2500)], 75), properties={"flow_L_s": 8}))
    return CadModel(f"bench_{nx}x{ny}x{nz}", objs, "mm")


def digest(r):
    blob = json.dumps({"status": r.final_status, "clr": sorted((k["a"], k["b"], k["status"], None if k["status"] == "CLEARANCE_VALID" else round(k["measured_mm"], 2)) for k in r.clearances),   # VALID pairs: verdict only (broad phase may record a lower bound)
                       "checks": sorted((c.component_id, c.name, c.status, c.section_id, None if c.calculated is None else round(c.calculated, 6)) for c in r.checks),
                       "conflicts": sorted((k["a"], k["b"], k["type"], k["severity"], k["section"]) for k in r.conflicts),
                       "errors": sorted(e["key"] for e in r.errors)}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def run():
    out = {}
    for name, dims in SIZES.items():
        m = build(*dims); eng = Engine()
        t = time.perf_counter(); r = eng.analyse(m); full = time.perf_counter() - t
        t = time.perf_counter(); eng.analyse(m, previous=r); same = time.perf_counter() - t
        m2 = m.clone(); o = m2.by_id()["C0_0_0"]; o.properties["axial_load_kN"] = 900
        t = time.perf_counter(); r2 = eng.analyse(m2, previous=r); inc = time.perf_counter() - t
        t = time.perf_counter(); full2 = Engine().analyse(m2); full2_t = time.perf_counter() - t
        out[name] = {"objects": len(m.objects), "sections": r.summary["occupied_sections"], "candidate_pairs": len(r.clearances), "full_s": round(full, 3), "unchanged_reanalysis_s": round(same, 4),
                     "one_change_incremental_s": round(inc, 3), "one_change_full_s": round(full2_t, 3), "digest_full": digest(r), "digest_incremental": digest(r2), "digest_fresh_after_change": digest(full2)}
    return out


if __name__ == "__main__":
    res = run()
    path = Path(sys.argv[sys.argv.index("--out") + 1]) if "--out" in sys.argv else None
    print(json.dumps(res, indent=1))
    if path:
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(res, indent=1))
