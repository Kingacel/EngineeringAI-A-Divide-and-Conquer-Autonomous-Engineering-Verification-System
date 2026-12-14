# Response to the review documents and AGENTS.md

Sources: `Original_EngineeringAI_Upload_Errors_PLE_Review.md`, `EngineeringAI_File_Changes_vs_Original.md`, `EngineeringAI_Full_PLE_Implementation_and_Release_Plan.md`, `AGENTS.md` (the competition's rules file - treated as authoritative).
**Scope kept:** only `ple_adapter/` and tests changed in this pass. The engineering core (`engineering_agent/`) is byte-identical to the previous version; its benchmark digests (small/medium/large) are unchanged.

## A. Errors found by checking the current project against AGENTS.md - FIXED in this pass
| # | Error | Rule | Fix | Test |
|---|---|---|---|---|
| 1 | The runner logged the first 160 characters of every tool result (file contents, command output) and task paths to the evaluator's log | AGENTS: "Never log or retain copies of task content" | log lines now carry only counts/status/size (`runner.py`, `task_tools.py`) | `NoTaskContentInLogs` (marker in a file and in command output must not appear in any log or harness output; scratch workspace must be gone) |
| 2 | On `cancel` the in-flight model request kept running until it answered | AGENTS: "stop in-flight model calls immediately" | model request runs on an abortable connection; cancel closes the socket (`model_client.py`); still honours HTTP(S)_PROXY | `test_cancel_closes_the_in_flight_model_connection_immediately`, `test_model_requests_go_through_the_egress_proxy` |
| 3 | `task_bash` clamped to a hard-coded 600 s instead of the task's `limits.exec_timeout_sec` | protocol `limits` | uses the task limit (`task_tools.py`) | `TaskLimitsAreHonoured` |
| 4 | Files over 10 MB could not be read at all (protocol: "read it in parts") | protocol file limits | parallel `dd`\|`base64` slices through `exec`, SHA-256 verified, up to 256 MiB (`bridge.py`) | `LargeFilesAreReadInParts` (12.3 MB, byte-exact) |
| 5 | Stale `protocol_verified` field in the delivery manifest | review "evidence" findings | removed (`deliverables.py`) | manifest tests |
| 6 | Regression introduced while fixing #2 (faster cancel overwrote the progress ledger in the final message) - caught by the existing deadline tests | six-hour plan | cancelled final message appends the ledger (`runner.py`) | `test_cancel_preserves_the_progress_ledger...` |
| 7 | Release-plan Stage D scenarios not demonstrated over the protocol | plan section 13 | added: read-input/write nested report, CAD staging (real clash found by the unchanged core), unsupported input reported honestly, cancel during a running command | `ReleasePlanScenarios` |
| 8 | No automated check with the kit's own key rule | AGENTS files stage | the kit's exact `KEY_RE` scan runs over every file | `OfficialKeyScanner` |

## B. Findings in the review documents that were ALREADY FIXED in earlier passes (verified again by tests)
Descriptor (`harness` key, name length, missing `install`) -> passes the official validator; assumed task frame / local-filesystem assumption / `summary` instead of `final_message` / missing `exec`-`read_file`-`write_file`-`http` -> the official `taskbridge.py` (byte-identical) with `ple_adapter/handler.py`; MCP through the `http` bridge (initialize, session + protocol headers, `notifications/initialized`, paginated `tools/list`, JSON/SSE, large catalogues, truncation); cancellation, deadline and reserve; evaluator-provided `MODEL_NAME`/`MODEL_BASE_URL`/`MODEL_API_KEY`, bounded retries, no retry of 400, usage reporting, provider fields preserved; pinned `requirements-ple.txt` (PyMuPDF/shapely are NOT needed on the PLE path - the end-to-end tests run in an environment without them); startup/frame limits come from the official taskbridge.

## C. NOT done - cannot be done here (needs Docker, the real gateway and your GitHub account)
`kit validate/check`, the Docker build and smoke/cancel stages, the 29-task public evaluation, `artifacts/` (must come from `eval/run.py`; never hand-made), model comparison, real six-hour run, GitHub commit/push and inner/outer repository check. The project is **PLE integration work in progress, not officially accepted** - this report does not claim otherwise.

## D. Notes on the four original CAD-core tests
`tests/test_incremental_edit.py`, `test_matrix_comparison.py`, `test_mode_comparison.py`, `test_public_contract.py` still fail only on import (`pymupdf`/`shapely` cannot be installed offline). They test the original drawing-to-CAD scripts, not the competition path, and were kept untouched. `pip install -r requirements.txt` on a normal machine should let them run (not verified here).

## E. Results
140 tests pass (two consecutive full runs, ~135 s each); engineering benchmark digests identical; measured cancel->done latency 0.20 s (was 2.0 s; limit 10 s).
