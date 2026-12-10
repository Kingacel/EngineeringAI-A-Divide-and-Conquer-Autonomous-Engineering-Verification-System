# Engineering Agent - enhancement of the CAD Core System

The original system turns drawing images into editable CAD (`scripts/`). This release adds `engineering_agent/`, which
verifies engineering models across disciplines and exposes everything as tools for an AI agent. The old scripts are
untouched and are reachable from the agent through the `cad_backend_doctor` tool.

## Pipeline (spec -> code)
| Spec section | Module | What it does |
|---|---|---|
| 3 Import/validate | `core/model.py`, `core/units.py` | JSON / OBJ / STL / IFC4-subset import, unit confirmation, invalid-object handling |
| 4 Segmentation | `spatial/matrix.py` | Sparse matrix `M<Q1,Q2,Q3>`, EMPTY sections kept but never computed |
| 5-6 Scan, merge | `spatial/scan.py` | 26-neighbour scan, union-find components (SM), explicit-topology groups (proximity never connects) |
| 7, 11 Clearance, clash | `analysis/clearance.py`, `core/geometry.py` | Signed distance (box/pipe/mesh-bbox), rule table, hard/clearance/access/design conflicts, rule-based priority |
| 8 Classification | `analysis/classify.py` | Type -> metadata -> name keywords -> geometry; low confidence -> UNCLASSIFIED |
| 9 Disciplines | `disciplines/*.py` | Structural, civil, electrical, mechanical, **machine design** (new) |
| 10, 13, 15, 17 Engine | `analysis/engine.py` | Per-section / per-component / model verdicts, errors, approved modifications, incremental revalidation |
| 12 Errors | `analysis/errors.py` | Error records with correction rules; nothing auto-applied |
| 16 Database | `data/database.py` | SQLite with every entity of the spec + standards table |
| 18 Standards | `data/reference.py` | Reference tables with `source` tags; project overrides via JSON |
| 19 Report | `analysis/report.py` | 18-section Markdown + JSON |
| Agent | `agent/` | Tool registry, OpenAI-compatible tool-calling loop, offline router, playbooks for the four task types in the requirement image |
| Competition | `harness.py`, `serve.py`, `submission.yaml` | Protocol-independent task runner (+ socket adapter to finish) |

## Honest limits
* **Illustrative data.** Cable ampacity, clearance rules and some limits (L/360, 3 % voltage drop, 40 % tray fill...) are
  placeholders. Checks that use them return `PROVISIONAL`; the model can never be `MODEL_VERIFIED` on them. Load project
  tables with `load_reference_overrides` / `ReferenceData.load_overrides`.
* **Geometry.** Meshes are evaluated through bounding boxes; IFC import/export supports axis-aligned extruded rectangles only.
  STEP/IGES/DWG need an external importer (FreeCAD/IfcOpenShell).
* **Calculations** are textbook/code-style single-member checks (simply supported beam, AISC E3 column, Darcy-Weisbach, ...),
  not a substitute for FEA or a stamped design.
* **Competition harness.** `serve.py` uses placeholder frames; adapt to the kit protocol and run `kit check`.
* Nothing was run against the real PLE dev tasks, so no score claims are made.

## Quick start
```
python -m engineering_agent demo demo_model.json
python -m engineering_agent analyse demo_model.json --out out
python -m engineering_agent agent "Size LV feeders, 3% voltage drop" feeders.json   # uses MODEL_BASE_URL if set, else offline
python -m unittest tests.test_engineering_agent -v
```

## Competition readiness (checked offline)
`python check_requirements.py` and `python smoke_test.py` verify what can be verified without the official kit:
model id, files, license, artifacts limits, stdlib-only server (own RFC 6455 implementation), bind-and-`done` smoke test.
Still required from you: copy the real frame schema from `submission-template` into `serve.parse_task`, run
`uv run python eval/run.py` (generates `artifacts/`), then `uv run python -m kit check` and `kit artifacts`, commit, push, and
write the 2,000-word Kaggle Writeup with the 3 figures. Because the container has no web search/keys, PDF/XLSX/DOCX readers use
optional libs (pypdf, openpyxl, python-docx) - add them to the install step if the template uses `uv`.


## AEC-Verify AI plan - implementation map (v5)
| Plan section | Implemented in | Notes |
|---|---|---|
| 5-6 grid, 27-cell scan, radius > 1 cell | `spatial/matrix.py` (`scan_neighbourhood`, `cells_for_radius`) | candidates only, deduplicated; radius derived from the required clearance |
| 7 grouping, no merge by proximity | `spatial/scan.py` | explicit `connects_to` only |
| 8.4 / 10.4 global + functional checks | `analysis/global_checks.py` | system connectivity, load path, cumulative voltage drop, drainage fall/outlet |
| 10.1 intentional intersections | `analysis/clearance.py` | `approved_intersections` -> `INTENTIONAL_INTERSECTION` |
| 11 rule database, 11.2 states | `rules/registry.py`, `core/states.py`, `examples/sample_rules/` | 7 states; draft rules can never PASS; rule-set version stored per run |
| 12 AI controls, 4.3 provenance | `agent/ai_assist.py`, `disciplines/base.py` | strict schemas, review queue, provenance downgrades checks |
| 13 corrections, safety levels 0-3 | `corrections/revisions.py` | propose -> impact -> human approve -> new revision -> rerun; rollback; level 4 deliberately absent |
| 15 data model | `data/database.py` | + revisions, runs, rules, proposed changes, audit events |
| 16 API | `api/server.py` | stdlib; token auth + roles; production should add TLS/rate limits (FastAPI port is mechanical) |
| 17 viewer | `viewer.py` | standalone HTML; cell sliders, 27-cell highlight, findings |
| 18 reports | `analysis/report.py` | + missing-input/review table, rules applied, change history/audit |

Agent safety: the agent can *propose* but not approve - `approve_change`, `rollback` and `confirm_suggestion` need a human `approver_token`
(env `AEC_APPROVER_TOKEN`), and the safety level can only be raised by a person (no agent tool exists for it).

Not done (plan phases that need infrastructure): IfcOpenShell/Open CASCADE adapters, PostgreSQL/PostGIS, Celery workers, React/Three.js UI,
PDF/image drawing interpretation with OCR, plumbing/fire-protection rule packs, Octree (a uniform grid is used, as the plan recommends first).


## PLE adapter (v6)
`ple_adapter/` keeps every competition-specific concern out of the engineering core: protocol (UNVERIFIED draft, overridable via `PLE_PROTOCOL_SPEC`),
remote file operations, workspace mirroring, deadlines/cancellation, MCP, resilient model client, planner, deliverable writers/validators/manifest, runner, server.
See `reports/IMPLEMENTATION_REPORT.md` for results, measurements and the list of items that still need the official kit.


## Official PLE integration and six-hour management (v7)
`serve.py` runs the official `taskbridge.py`; `ple_adapter/handler.py` is the handler. Container access: `bridge.py` (async/sync), `task_tools.py`, `mcp.py`.
Execution management for the 6-hour per-task limit: `ple_adapter/deadline.py` (hard) and `ple_adapter/execution.py` (stage budgets, monitor, time coach, progress ledger).
Reports: `reports/PLE_INTEGRATION_REPORT.md`, `reports/SIX_HOUR_REPORT.md`; resume file: `SIX_HOUR_INTEGRATION_PROGRESS.md`.
