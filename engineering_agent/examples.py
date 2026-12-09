"""Built-in sample model used by `python -m engineering_agent demo`, the tests and the docs.

HOW IT WORKS: a tiny steel frame bay (column + connected beam), an HVAC duct that clashes with
the beam, a chilled-water pipe, a cable feeder and a switchboard with a maintenance envelope.
"""
from .core.geometry import AABB, BoxShape, PipeShape
from .core.model import CadModel, CadObject


def demo_model() -> CadModel:
    return CadModel("demo_plant_room", [
        CadObject("C1", "Column C1", "column", material="steel_A992", shape=BoxShape(AABB((0, 0, 0), (300, 300, 4000))), properties={"axial_load_kN": 900}),
        CadObject("B1", "Beam B1", "beam", material="steel_A992", shape=BoxShape(AABB((0, 0, 4000), (6000, 250, 4400))), connects_to=["C1"],
                  properties={"w_dead_kN_m": 10, "w_live_kN_m": 8}),
        CadObject("D1", "Supply duct", "duct", shape=PipeShape([(500, 125, 3900), (5500, 125, 3900)], 200)),
        CadObject("P1", "Chilled water pipe", "pipe", shape=PipeShape([(500, 2000, 3000), (5500, 2000, 3000)], 80),
                  properties={"flow_L_s": 20, "inner_diameter_mm": 150, "heat_kW": 400, "delta_T_K": 5.5}),
        CadObject("K1", "Feeder to pump", "cable", shape=PipeShape([(500, 4000, 2500), (5500, 4000, 2500)], 15),
                  properties={"load_kW": 30, "length_m": 60, "voltage_V": 400}),
        CadObject("SB1", "Switchboard SB1", "switchboard", shape=BoxShape(AABB((6500, 3500, 0), (7500, 4000, 2000)))),
        CadObject("PU1", "Pump PU1", "pump", shape=BoxShape(AABB((7800, 3500, 0), (8400, 4000, 800))),
                  properties={"flow_L_s": 20, "head_m": 30, "rated_power_kW": 11}),
    ], units="mm")
