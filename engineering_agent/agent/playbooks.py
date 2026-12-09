"""AI AGENT LAYER (3/4) - task playbooks derived from the requirement image.

HOW IT WORKS
    The image shows four representative engineering tasks. Each becomes a playbook: a short,
    ordered engineer's workflow plus the tools and the checks that must be shown in the
    deliverable. The agent injects the matching playbook into its prompt (or the offline
    router prints it), which steers a model toward how a licensed engineer would proceed:
    read ALL inputs, extract requirements, calculate, cross-check, state assumptions.
"""
from __future__ import annotations

PLAYBOOKS = {
    "structural_roof_deck": {
        "title": "(A) Structural - roof deck design (steel deck & joists for gravity, snow drift & shear)",
        "keywords": ["roof deck", "joist", "snow", "drift", "diaphragm", "steel deck", "gravity", "structural"],
        "steps": ["Inventory the input files (drawings, specs, geotech/site snow data); note jurisdiction and code edition.",
                  "Extract geometry: bay spans, joist spacing, deck span, roof steps / adjacent higher roofs (drift fetch lu).",
                  "Compute loads: dead, roof live, ground->flat-roof snow (snow_loads), drift surcharge at roof steps, wind/seismic if given.",
                  "Apply load combinations; size deck/joists (bending, shear, deflection) and check diaphragm shear.",
                  "Cross-check against drawing callouts and units; list assumptions and any missing data.",
                  "Deliver calculation memo + member schedule; run clash check if a 3D model exists."],
        "tools": ["snow_loads", "beam_check", "import_model", "analyse_model", "write_report"]},
    "civil_site_design": {
        "title": "(B) Civil - campus & wetland buffer site layout (IFC)",
        "keywords": ["site", "wetland", "buffer", "grading", "campus", "utility route", "ifc", "civil"],
        "steps": ["Read boundary, topography, wetland delineation and setback rules (state the jurisdiction).",
                  "Place buildings so every footprint keeps the required buffer from the wetland (buffer_check).",
                  "Set grading with minimum drainage slopes; size storm drains (manning_capacity); estimate cut/fill.",
                  "Route utilities without conflicts; check clearances between utilities and buildings.",
                  "Export clash-free IFC4 (export_ifc) and re-run analyse_model to prove zero clashes."],
        "tools": ["buffer_check", "manning_capacity", "export_ifc", "analyse_model"]},
    "electrical_cable_sizing": {
        "title": "(C) Electrical - switchboard & feeder layout, LV cable sizing (32 feeders, voltage-drop limits)",
        "keywords": ["cable", "feeder", "voltage drop", "switchboard", "lv", "branch circuit", "electrical"],
        "steps": ["Build the feeder schedule: load (kW/A), voltage, phases, power factor, route length per feeder.",
                  "Load the project ampacity table (load_reference_overrides) - do not rely on the illustrative table.",
                  "Size every feeder for ampacity (with derating) AND voltage drop (size_cables).",
                  "Check tray fill, separation from other services and switchboard access clearances.",
                  "Report the schedule with calculated vs allowed values per feeder."],
        "tools": ["size_cables", "load_reference_overrides", "analyse_model", "write_report"]},
    "mechanical_cooling_lcc": {
        "title": "(D) Mechanical - cooling loop to reject facility heat; cooling-tower 25-year life-cycle cost",
        "keywords": ["cooling tower", "cooling loop", "chilled", "heat rejection", "lcc", "life-cycle", "life cycle", "pump", "mechanical"],
        "steps": ["Establish heat load and delta-T; compute required flow (Q = m cp dT).",
                  "Size pipes (velocity limit, pressure drop) and the pump (hydraulic power / efficiency).",
                  "Compare candidate towers/plants: capital, energy, water, chemicals, maintenance, replacements.",
                  "Compute 25-year present-value LCC (life_cycle_cost) with stated discount and escalation rates.",
                  "Recommend the lowest-LCC option that meets the thermal duty; list assumptions."],
        "tools": ["pipe_hydraulics", "life_cycle_cost", "analyse_model"]},
    "machine_design": {
        "title": "Machine design - shafts, bearings, fasteners",
        "keywords": ["shaft", "bearing", "bolt", "gear", "machine design", "torque"],
        "steps": ["Collect loads, speed, materials; compute stresses (shaft_check); verify bearing L10 life and bolt proof load."],
        "tools": ["shaft_check", "analyse_model"]},
}


def detect_playbook(text: str):
    t = text.lower()
    scores = {k: sum(w in t for w in v["keywords"]) for k, v in PLAYBOOKS.items()}
    best = max(scores, key=scores.get)
    return (best, PLAYBOOKS[best]) if scores[best] else (None, None)
