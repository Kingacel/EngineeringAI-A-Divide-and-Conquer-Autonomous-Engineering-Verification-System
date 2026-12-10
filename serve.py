"""PLE competition server entry point (needs `websockets`, see requirements-ple.txt). All logic lives in ple_adapter/ (kept apart from the engineering core).

HOW IT WORKS: `python serve.py` runs the OFFICIAL taskbridge (WebSocket on 0.0.0.0:$PORT, frame validation, request ids, cancel, one final `done`)
with `ple_adapter.handler.solve` as the handler (container access, deadlines, MCP, model, deliverable verification). `python serve.py --local TASK_DIR OUT_DIR` runs one task
on local folders without a socket (original local workflow). 
"""
import sys

if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "--local":
        from harness import run_task
        print(run_task(sys.argv[2], sys.argv[3])["answer"])
    else:
        import taskbridge                      # the official serve-protocol implementation (vendored unmodified)
        from ple_adapter.handler import solve
        taskbridge.run(solve)
