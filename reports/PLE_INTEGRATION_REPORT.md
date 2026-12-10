# PLE integration report (official kit `ple-main.zip`, plan `PLE_Integration_Full_Plan_v2.md`)

## What was wrong (confirmed against the official kit)
1. `submission.yaml` used unofficial keys (`harness`) and an invalid name -> **rejected by the official validator** (`kit/spec.py`); now valid.
2. The wire protocol was invented (custom `request/response` frames, `exec/read_file/...` initiated by the harness over its own server). The real protocol is `taskbridge.py` (`task`/`exec`/`read_file`/`write_file`/`http`/`log`/`usage`/`done`, numeric ids, `cancel`, max 8 requests in flight, 10 s cancel grace). **Replaced**: `serve.py` -> official `taskbridge.run(handler)`.
3. Model: no `MODEL_NAME`, `temperature` sent (Claude Opus 5.5 answers 400), no usage reports, retries on 400. **Fixed** (`model_client.py`).
4. MCP: direct network access; the real path is `session.http` only. **Fixed** (`mcp.py` through the environment; large catalogues via search+call meta tools).
5. Input handling assumed an input list; real tasks give an instruction + workdir. **Fixed**: inventory + selective fetch; container tools (`task_*`).
6. Failure masking found by the new tests: a failing model path fell back to the offline demo router (nonsense text) and swallowed cancellation. **Fixed** (opt-in `offline_fallback=False`, `reraise`).
## Verified
`submission.yaml` passes the vendored official validator; `taskbridge.py` is byte-identical to the official sample; every frame the harness emits is validated with the official `parse_frame` / `check_request` / `check_usage` in 16 end-to-end tests (smoke, MCP via the official stub, cancel, deadline, retries, redaction, 5 MB chunked push, bad request, missing model settings).
## Not verified (needs Docker/gateway)
`uv run python -m kit check`, dev-set evaluation, artifacts, the real `websockets` package (tests use a labelled shim), real egress proxy and model gateway. See `SIX_HOUR_INTEGRATION_PROGRESS.md` section 8.
