# SIX_HOUR_INTEGRATION_PROGRESS

_Written so a new session (or a new Claude usage window) can continue without repeating work. Update it whenever a stage changes._

## 0. Three different limits - do not confuse them
| Limit | What it is | Where handled |
|---|---|---|
| **Claude's own usage limit** | how much Claude can work in one window; not part of the product | this file (resume instructions below) |
| **Individual tool timeouts** | e.g. one shell command, one model call, one MCP request | clamped to the working time left: `task_tools.clamp`, `ResilientLLM` (deadline-aware), `McpClient._rpc` |
| **Competition limit: 6 h per task** | each task must finish (and have written its deliverables) inside 6 hours | `ple_adapter/deadline.py` (hard) + `ple_adapter/execution.py` (stage budgets, monitor, coach, ledger) |

## 1. Current development stage
**Six-hour deadline integration: implemented and tested (logic + short real-clock runs). NOT demonstrated on a real 6-hour task.**
Preceding stages (all done, see `reports/`): engineering core + plan features, performance work, PLE adapter rebuilt on the OFFICIAL `taskbridge.py`.

## 2. Completed implementation
- Investigation of the combined-run test errors: **root cause found and fixed** (a fake `urllib.request.urlopen` left installed by a model-client test hijacked later tests' HTTP calls; reproduced deterministically, fixed, guarded by `tests/test_zz_isolation.py`).
- `ple_adapter/execution.py` (NEW): `capped_budget` (never above 6 h; 6 h when no limit declared), `ExecutionBudget` (the 8-stage planning model as weights, normalised, adapted per task type), `ExecutionMonitor` (task id, timer, initial state, stage records, resource snapshot, 1.5x overrun warnings - never enforced), `TimeCoach` (model notices at 50/75/90 % and at wrap-up), `Progress` (ledger that keeps `session.final_message` truthful).
- `ple_adapter/runner.py`: stages `analysis -> processing -> (protection) -> verification -> submission`; monitor/coach/progress wired in; execution summary in the final message and manifest; stage timings in `RunResult.timings`.
- Clamps: `task_bash` and local `run_python` timeouts <= usable time left (refuse when ~0); MCP request timeout clamped by the deadline.
- `engineering_agent/agent/agent.py`: one optional hook `nudge` (default off) + earlier opt-in `offline_fallback` / `reraise` (defaults keep the old local behaviour).
- `ple_adapter/task_context.py`: `budget_s()` capped at 6 h.
- Not touched: spatial engine, discipline modules, rules, clash/clearance algorithms.

## 3. Completed tests (140 pass after the AGENTS.md pass - see reports/REVIEW_FINDINGS_RESPONSE.md; earlier 129)
`tests/test_deadline_budget.py` (16): budget model/scaling/adaptation, cap, monitor, coach, clamps (exec, run_python, MCP), ledger, **simulated 6 h run on a fake clock**, **real-clock recovery runs** (timeout recovery, cancel preserving progress, normal run).
`tests/test_zz_isolation.py` (3): urlopen restored, environment restored, no leaked child processes.
Earlier: engineering (24), plan features (23), incremental-equivalence (3), secret scan (3), adapter components (42), official-protocol end-to-end (16).

## 4. Remaining tests / work
- A real 6-hour task: impossible in the build sandbox (no model gateway, per-command time limits). Needs the official evaluator.
- `uv run python -m kit check` and dev-set evaluation (Docker + gateway), with the REAL `websockets` package (tests use a clearly-labelled shim: `tests/shims/`).
- Stress the wrap-up reserve with a 10 MB deliverable and many deliverables on a real container.

## 5. Known errors / caveats
- 4 original CAD-core test modules fail at import (`pymupdf`/`shapely` not installable offline) - unchanged baseline.
- The brief's budget table adds up to **380 minutes, not 360** (documented in `execution.py`; weights are normalised so targets always sum to the real budget).
- Stage targets are SOFT (warnings/coaching). The only hard guarantees are the deadline reserve, clamped timeouts and cancellation.

## 6. Files modified in this stage
New: `ple_adapter/execution.py`, `tests/test_deadline_budget.py`, `tests/test_zz_isolation.py`, `SIX_HOUR_INTEGRATION_PROGRESS.md`, `reports/SIX_HOUR_REPORT.md`, `reports/PLE_INTEGRATION_REPORT.md`.
Changed: `ple_adapter/{runner,task_tools,mcp,task_context}.py`, `engineering_agent/agent/agent.py` (hook only), `check_requirements.py`, `tests/test_ple_official.py` (diagnostics), `tests/test_ple_adapter.py` (urlopen isolation fix).

## 7. Current execution-management design
`handler.solve` -> `Guard(Deadline(capped time left), CancelToken)` -> `TaskRunner.run`: monitor starts (task id, limits, resources) -> inventory/plan -> budget targets -> pre-analysis (CAD pipeline only) -> agent loop (stop hook = cancelled or in reserve; coach notices; task_* tools clamped) -> if out of time: `protection` stage -> collect/verify/deliver (may use the reserve) -> final message from the verified manifest + execution summary. Reserve = 8 % of the budget clamped to 20-240 s (6 h task: 240 s, like the official sample's wrap-up).

## 8. Exact next action
Run the official checks with Docker and the real gateway: `uv run python -m kit check <this repo>` then `uv run python eval/run.py <this repo>` for >= 2 models; read `final_message` Execution lines and `usage` to tune the reserve (consider raising it for 6 h tasks) and the coach thresholds. Do not claim six-hour compliance before a real long task has completed.

## Resume instructions (new session / new usage window)
1. Read this file and `reports/SIX_HOUR_REPORT.md`. 2. `python -m unittest tests.test_aec_plan tests.test_deadline_budget tests.test_engineering_agent tests.test_incremental_equivalence tests.test_no_secrets tests.test_ple_adapter tests.test_ple_official tests.test_zz_isolation` (expect 129 OK). 3. `git status`/diff to see changes. 4. Continue from section 8; do not redo sections 2-3.

## Update after the AGENTS.md review pass
Fixed: task content in logs, abortable model calls on cancel, task exec limit, files >10 MB in parts, stale manifest field, cancelled-message ledger regression. Details and tests: `reports/REVIEW_FINDINGS_RESPONSE.md`. Cancel->done latency now ~0.2 s. Next action unchanged (section 8: official Docker checks).
