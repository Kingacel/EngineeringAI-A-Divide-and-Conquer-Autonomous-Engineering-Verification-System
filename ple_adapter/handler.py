"""The harness entry the official taskbridge calls: `async def solve(session) -> str` (docs/protocol.md; sample_submissions/taskbridge.py).

HOW IT WORKS
    taskbridge accepts the evaluator's WebSocket, parses/validates the task frame, builds a `Session`, awaits this coroutine and sends the
    single final `done` carrying the returned text (or `session.final_message` if cancelled / on error). Here:
      1. TaskContext is read from the session (instruction, workdir, limits, MCP servers, time left).
      2. A Guard = Deadline(session.time_left()) + CancelToken; a watcher coroutine sets the token when the evaluator cancels.
      3. The synchronous TaskRunner runs in a worker thread; its container access goes through TaskbridgeRemoteEnv (LoopBridge -> Session).
      4. Hooks forward progress to `session.log` (redacted, bounded), token usage to `session.usage` (once per successful model call) and keep
         `session.final_message` current, so even a cancelled task reports what was really achieved.
    The returned text is the runner's truthful final message (built from the verified delivery manifest).
"""
from __future__ import annotations

import asyncio
import os

from .bridge import LoopBridge, TaskbridgeRemoteEnv, redact, watch_cancel
from .deadline import CancelToken, Deadline, Guard
from .runner import Hooks, TaskRunner
from .task_context import TaskContext

LOG_LINES = 400
LOG_CHARS = 1500


async def solve(session, runner: TaskRunner | None = None) -> str:
    ctx = TaskContext.from_session(session)
    loop = asyncio.get_running_loop()
    bridge = LoopBridge(loop)
    token = CancelToken()
    watcher = asyncio.create_task(watch_cancel(session, token))
    secrets = [os.environ.get(k, "") for k in ("MODEL_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY")]
    count = {"n": 0}

    def log(text):
        if count["n"] >= LOG_LINES:
            return
        count["n"] += 1
        bridge.fire(session.log(redact(str(text), secrets)[:LOG_CHARS]))

    def usage(model, i, o, cached):
        bridge.fire(session.usage(model, int(i), int(o), int(cached)))

    def final(text):
        session.final_message = redact(str(text), secrets)[:15000]

    guard = Guard(Deadline(max(ctx.budget_s(), 10.0)), token)
    env = TaskbridgeRemoteEnv(session, bridge, ctx)
    runner = runner or TaskRunner()
    try:
        result = await asyncio.to_thread(runner.run, ctx, env, guard, Hooks(log, usage, final))
        message = redact(result.final_message, secrets)
        session.final_message = message
        return message
    finally:
        watcher.cancel()
