> **SUPERSEDED in part.** This report was written before the official PLE kit was available. Its statements that the protocol, `submission.yaml` and `serve.py` are unverified drafts are obsolete - see `reports/PLE_INTEGRATION_REPORT.md` and `reports/SIX_HOUR_REPORT.md`. Its performance and secret-scan sections remain valid.

# Implementation report - Google PLE compliance and performance upgrade

**Read this first.** The official PLE kit (`google-research/ple`), the PLE dev tasks, the model proxy and any credentials were
**not reachable** from the build sandbox (no network). Therefore nothing below claims official compliance: the wire protocol and
`submission.yaml` fields are an *unverified, isolated draft*, no official check was run, no dev-set evaluation was run, no artifacts
were generated, and no model comparison was possible. Everything that *could* be verified locally was implemented and tested.

## 1. Summary of changes
1. **Defect fixed (reproduced first):** incremental re-analysis returned different findings than a fresh analysis of the same model
   (previous run's global checks were carried over and recomputed -> duplicates). Test `tests/test_incremental_equivalence.py` failed 3/3,
   root cause confirmed, one-line fix in `analysis/engine.py` (global checks are never reused). Rules, tolerances and clearances were not touched.
2. **Performance** (measured, findings identical): bounding-box broad phase (plan 5.4), exact segment-to-box distance (replaces an 80-step
   search; max deviation 2.9e-10 mm over 20,000 random cases), per-component indexes in the verdict stage, O(n log n) load-path check,
   symmetric candidate-pair scan, reuse of unchanged clearance pairs on re-analysis. Global checks are always re-run (dependency-aware).
3. **Separate PLE adapter** `ple_adapter/` (engineering core does not import it - enforced by `check_requirements.py`): protocol layer,
   multiplexed WebSocket connection (ids, timeouts, cancel, drop handling, frame-size limits, exactly-one final frame), remote
   exec/read_file/write_file/http, workspace mirroring (necessary files only, structure preserved, cache, parallel reads, hash-verified
   write-back, path-traversal rejection), deadline/reserve/cancellation, MCP client (stdio + HTTP, pagination, truncation, errors),
   resilient model client (OpenAI-style / Anthropic / Gemini adapters, bounded retries, Retry-After, deadline-aware, token tracking,
   host allow-list, context trimming), task planner (no forced CAD pipeline), deliverable writers + independent validators + delivery manifest,
   task runner and server. `serve.py` is now a thin entry point; the original local workflow (`serve.py --local`, `harness.run_task`) is kept.
4. **Deliverables** written and *re-opened/validated*: PDF, DOCX, XLSX, CSV, JSON, MD/TXT, DXF, IFC4 (axis-aligned boxes; re-import + zero-hard-clash check).
   STEP: validated structurally only; **no STEP exporter** (reported as UNSUPPORTED, never faked).
5. **Privacy/secret cleanup:** see section 5.

## 2. Files
**Newly created:** `ple_adapter/` (`__init__, protocol, remote, workspace, deadline, planner, deliverables, model_client, mcp, runner, server`.py),
`engineering_agent/agent/context.py`, `scripts/benchmark.py`, `scripts/scrub_metadata.py`, `scripts/compare_models.py`, `tests/test_ple_adapter.py`,
`tests/ple_helpers.py`, `tests/test_incremental_equivalence.py`, `tests/test_no_secrets.py`, `requirements-harness.txt`, `.gitignore`, `reports/*`.

**Modified:** `engineering_agent/analysis/engine.py` (bug fix + reuse + indexes), `analysis/clearance.py` (broad phase, pair reuse),
`analysis/global_checks.py` (load-path complexity), `core/geometry.py` (exact segment-box distance; old version kept as test reference),
`spatial/scan.py` (pair generation), `agent/agent.py` (stop/acceptance hooks, trimmed context), `wsproto.py` (frame-size limit),
`serve.py` (delegates to adapter), `check_requirements.py`, `site/assets/freecad-input.png` + `freecad-synthetic.png` (metadata removed, pixels identical).

**Preserved without modification:** all original CAD Core scripts (`scripts/*.py` except the three new ones), `docs/public`, `drawings/`, `config/`,
and in `engineering_agent/`: `core/model.py, core/units.py, core/states.py`, all `disciplines/*`, `analysis/classify.py, errors.py, report.py`,
`rules/registry.py`, `corrections/revisions.py`, `data/*`, `agent/tools.py, playbooks.py, ai_assist.py, llm.py, fileio.py`, `viewer.py`, `api/server.py`.

## 3. Tests
| | before | after |
|---|---|---|
| Our engineering + plan tests | 47 pass | 100 pass (incl. 53 new: adapter 47, incremental equivalence 3, secret scan 3) |
| Original CAD-core test modules (4) | 4 import errors (`pymupdf`, `shapely` not installable offline) | unchanged - same 4 errors, same cause; not caused by this work |
Baseline saved in `reports/baseline_tests.txt`. The simulated evaluator in `tests/ple_helpers.py` uses the *assumed* frame shapes - these tests prove internal consistency, **not** compatibility with the real protocol.

## 4. Performance (`python scripts/benchmark.py`; synthetic steel-frame buildings; same machine, before = v5 code)
| size | objects | full before | full after | speed-up | 1-change incremental before | after | speed-up | findings identical |
|---|---|---|---|---|---|---|---|---|
| small | 44 | 0.045 s | 0.012 s | 3.8x | 0.045 s | 0.007 s | 6.4x | yes |
| medium | 1149 | 1.579 s | 0.715 s | 2.2x | 1.656 s | 0.403 s | 4.1x | yes |
| large | 7013 | 47.387 s | 5.263 s | 9.0x | 55.843 s | 3.579 s | 15.6x | yes |

"Findings identical" compares verdicts, check values, sections, conflicts and errors (VALID far-apart pairs may now record a bounding-box lower bound for the distance, flagged `measured_exact: false`;
their verdict is unchanged). Incremental == fresh analysis in all three sizes after the fix. Not parallelised (2-CPU target).

## 5. Personal data / secrets
Scanned all 107 files: **no API keys, tokens, e-mail addresses, private keys or credential files** found; `config/astra-example.json` contains only `REPLACE_WITH_...` placeholders.
Found and fixed: two PNGs embedded a local Windows path with a company/project folder name, author and timestamps in their metadata -> scrubbed (pixels verified identical).
Added: `.gitignore` for secrets, `scripts/scrub_metadata.py --check`, `tests/test_no_secrets.py`. **Left in place, your decision:** public links to the upstream
project's GitHub account/Pages site in `README.md`, `EVOLVING_CAD_AGENT_PLAN.md`, `docs/public/experiments.md`, `scripts/build_public_site.py` and generated `site/*.html`
(attribution to the original repository; replace with your own repo URL before publishing if desired). `drawings/disegno_04.pdf` keeps its title/creation-date metadata only.

## 6. Official Google PLE validation - NOT DONE
`kit check`, `kit artifacts`, `eval/run.py`, the 29 dev tasks, multi-model comparison and artifact generation could not run (no network/kit/credentials).
`scripts/compare_models.py` is a local structural runner for when tasks are available; it does not produce engineering scores.

## 7. Remaining blockers (what you must do)
1. Clone `google-research/ple`, copy the real frame schema and limits into `ple_adapter/protocol.py` (or a JSON via `PLE_PROTOCOL_SPEC`, set `verified: true`), fix `submission.yaml` to the official schema (install/start commands, fields).
2. `uv run python -m kit check ../my-harness`; `uv run python eval/run.py ../my-harness` for at least two models; `uv run python -m kit artifacts ../my-harness`.
3. Investigate low-scoring dev tasks from real results; commit with `artifacts/`; write the Writeup from real numbers (figures need measurements).
4. IFC output is checked by this project's own reader only - validate with IfcOpenShell/the official verifier. No STEP writer exists.
5. Not implemented: real PDF/drawing interpretation of scanned sheets, parallel clash checking, true IFC geometry beyond extruded boxes.

## 8. Commands
```
python -m unittest tests.test_engineering_agent tests.test_aec_plan tests.test_incremental_equivalence tests.test_ple_adapter tests.test_no_secrets
python smoke_test.py            # evaluator-style bind + done frame (simulated)
python check_requirements.py    # offline pre-flight (fails on the items in section 7 - by design)
python scripts/benchmark.py --out reports/perf_after.json
python scripts/scrub_metadata.py --check
python serve.py                 # PORT=8080 ; or: python serve.py --local TASK_DIR OUT_DIR
```
