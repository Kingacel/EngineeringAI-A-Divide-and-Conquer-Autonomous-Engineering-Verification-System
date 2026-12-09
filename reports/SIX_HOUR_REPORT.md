# Six-hour deadline integration - final report

**No claim of six-hour compliance is made.** What is shown: the logic (simulated on a fake clock) and the recovery behaviour with real clocks and short budgets (seconds). A real 6-hour task needs the official evaluator and model gateway, which are not available in the build sandbox.

## 1. Already available before this stage
Deadline with wrap-up reserve; cancel token; model-call timeouts clamped to the time left and retries that never sleep into the reserve; stop hook in the agent loop; acceptance check that ends the loop; wrap-up collection/verification/delivery; truthful final message; honest NOT_WRITTEN/UNSUPPORTED reporting.

## 2. Gaps found by the investigation (and what was changed)
| Gap | Change (smallest component) |
|---|---|
| no stage budgets / "taking too long" detection | `execution.ExecutionBudget`, `ExecutionMonitor` (soft, never cuts correctness work) |
| no task id / initial state / resource record | `ExecutionMonitor.initial_state` (+ per-stage RSS, threads, free disk) |
| model unaware of time | `TimeCoach` notices at 50/75/90 % and wrap-up via the optional agent `nudge` hook |
| `task_bash`, local `run_python`, MCP requests could outlive the working time | clamped to usable time left; refuse when ~0 |
| progress lost on cancel | `Progress` ledger keeps `session.final_message` current (stage, last agent text, last verified deliverables) |
| 6 h cap only implicit | `capped_budget` / `TaskContext.budget_s()` (never > 6 h; 6 h when undeclared) |
| execution time not reported | summary line in the final message + `RunResult.timings` (`stages_s`, `stage_targets_s`, `initial_state`) |
Finding: the brief's table totals **380 min**, not 360; used as weights and normalised.

## 3. Test results
129 tests, 3 consecutive full runs: OK (~71 s each). 4 original CAD-core modules: same pre-existing import errors (`pymupdf`). Combined-run errors: **both explained by one cause** (leaked fake `urlopen` from my own test; reproduced: with the leak the MCP end-to-end test fails, with it restored it passes); fixed and guarded by `tests/test_zz_isolation.py` (also verifies environment restoration and no leaked child processes).
Verified: cancellation (cancel -> `done` within the 10 s grace), deadline enforcement (no model call after the working time, wrap-up still delivers), timeout recovery (finished deliverable preserved when the model hangs), final artifact generation (deliverables verified in the container, honest manifest).

## 4. Measurements (this sandbox: 1 CPU, offline, `websockets` shim, fake model)
| What | Result |
|---|---|
| smoke task end-to-end (excl. process start) | 0.05-0.07 s, 18 frames, 5 requests, 2 usage frames |
| harness process start until listening | ~0.2-0.3 s |
| cancel -> `done` | 2.0 s (limit 10 s; includes taskbridge's own 2 s pre-cancel grace) |
| timeout recovery, 24 s budget, model hangs after the file exists | `done` at 16.0 s (reserve 8 s), file preserved |
| simulated 6 h run (fake clock, model "thinks" 2 h/3.9 h/0.1 h per call) | exactly 3 model calls, wrap-up delivered, `processing` = 6.00 h, overrun warning logged |
| core performance (unchanged by this stage) | large model: old code 66.65 s vs current 7.04 s on this machine (9.5x); findings digests identical |

## 4b. Budget table (6 h, default weights, calculation-type task)
interpretation 14.6 min, input preparation 29.1, spatial analysis 26.2, engineering calculations 131.0, error correction 43.7, final verification 37.8, artifact generation 19.4, safety margin 58.2 (sums to 360). For a 3D task spatial analysis becomes 105.8 min and calculations 73.3. Targets are soft; the hard reserve is 240 s at 6 h.

## 5. Remaining incomplete
Real 6 h run; official `kit check`; dev-set evaluation; the real `websockets` package; stress of the wrap-up with large/many deliverables.

## 6. Remaining risks
1. **Reserve may be too small for large wrap-ups**: 240 s at 6 h (matches the official sample) versus the brief's 60-min margin, which is only a soft target here. Measure on the real container; raise `Deadline` reserve if wrap-up approaches it.
2. A single model call can use up to the working time left; a hung call at hour 5 still leaves only the reserve (by design) - the coach and clamps limit but cannot predict this.
3. Local engineering analysis (`analyse_model`) is not interruptible; measured 7 s for 7,000 objects, so low risk, but a much larger model could exceed the stage target (it would only warn).
4. Soft stage targets rely on the model heeding coach notices; hard limits are the reserve, clamps and cancellation.
5. Everything above was exercised against an emulated evaluator, not the real one.
