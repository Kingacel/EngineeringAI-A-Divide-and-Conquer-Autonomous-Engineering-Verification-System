"""3D construction building sample: steel frame, roof deck and joists, bracing, plant and site."""
from .core.geometry import AABB, BoxShape, PipeShape
from .core.model import CadModel, CadObject


def building_model() -> CadModel:
    objs = []

    def box(kind, lo, hi, material="steel_A992"):
        i = f"{kind}-{len(objs) + 1}"
        objs.append(CadObject(i, i, kind, material=material, shape=BoxShape(AABB(lo, hi))))

    def run(kind, a, b, r):
        i = f"{kind}-{len(objs) + 1}"
        objs.append(CadObject(i, i, kind, shape=PipeShape([a, b], r)))

    X, Y, Z = (0, 7500, 15000, 22500), (0, 6000, 12000), (3600, 7200)
    for x in X:
        for y in Y:
            box("column", (x - 100, y - 100, 0), (x + 100, y + 100, 7200))
    for z in Z:
        for y in Y:
            for x in X[:-1]:
                box("beam", (x + 100, y - 75, z - 350), (x + 7400, y + 75, z))
        for x in X:
            for y in Y[:-1]:
                box("beam", (x - 75, y + 100, z - 350), (x + 75, y + 5900, z))
    for k in range(16):
        box("joist", (k * 1500 - 40, 0, 7200), (k * 1500 + 40, 12000, 7450))
    for x in X[:-1]:
        box("slab", (x, 0, 7450), (x + 7500, 12000, 7500), "steel_deck")
    for z in (0, 3600):
        run("brace", (22500, 0, z), (22500, 6000, z + 3250), 60)
        run("brace", (22500, 6000, z), (22500, 0, z + 3250), 60)
    box("transformer", (-5000, 1000, 0), (-3200, 3000, 2000))
    box("switchboard", (-5000, 4500, 0), (-4200, 8500, 2200))
    for k in range(4):
        box("cooling_tower", (25500, k * 3000, 0), (27500, k * 3000 + 2000, 3200))
    run("pipe", (24500, 0, 500), (24500, 11000, 500), 100)
    return CadModel("steel_frame_building", objs, units="mm")
