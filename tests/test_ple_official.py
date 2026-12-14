"""Official-protocol conformance and end-to-end tests: the real `serve.py` + the official `taskbridge.py`, driven by an emulated evaluator
that validates every frame with the OFFICIAL kit validators (tests/official_kit/).

HOW IT WORKS: each test spawns `python serve.py` (PORT + MODEL_* injected like the evaluator does), points it at a local fake model endpoint, runs
tests/official_evaluator.Evaluator against it and inspects what happened in the "task container" (a temp directory). When the real `websockets`
package is not installed (offline sandbox) the tests put tests/shims first on PYTHONPATH - a minimal stand-in used ONLY for testing. Not covered
(needs Docker/network): the real egress proxy, resource limits and the real model gateway. See reports/IMPLEMENTATION_REPORT.md.
"""
import asyncio
import hashlib
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

import official_evaluator as oe
import taskbridge
from fake_model import FakeModel, text, tool_call
from official_kit import protocol as official_protocol
from official_kit import spec as official_spec

SMOKE = ("Create a file named `hello.txt` in the current working directory (`{wd}`) whose entire content is the single line:\n\nHELLO\n\n"
         "Do not create any other files. When the file exists, reply with the word done and stop.")


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class Harness:
    """Context manager: fake model + serve.py + temp container."""

    def __init__(self, script, model_env=True, mcp=False, **ev_kw):
        self.script, self.model_env, self.ev_kw, self.want_mcp = script, model_env, ev_kw, mcp
        self.tmp = tempfile.TemporaryDirectory(); self.wd = Path(self.tmp.name) / "app"; self.wd.mkdir()
        self.fm = FakeModel(script); self.port = free_port(); self.stub = None; self.word = None; self.out = ""

    def __enter__(self): return self
    def __exit__(self, *a):
        self.fm.close(); self.tmp.cleanup()
        if self.stub: self.stub.kill()

    def run(self, instruction, **extra):
        env = {"MODEL_NAME": self.fm.model, "MODEL_BASE_URL": self.fm.base, "MODEL_API_KEY": self.fm.key} if self.model_env else {}
        servers = []
        if self.want_mcp:
            mport = free_port(); self.stub, self.word = oe.start_mcp_stub(mport)
            servers = [{"name": "apps", "url": f"http://127.0.0.1:{mport}/mcp/", "transport": "streamable-http"}]
        proc = oe.spawn_harness(self.port, {**env, **extra.pop("env", {}), "HOME": self.tmp.name, "TMPDIR": self.tmp.name}, ROOT)
        try:
            assert oe.wait_listening(self.port, 30), "serve.py did not start listening"
            self.t0 = time.monotonic()
            self.ev = asyncio.run(oe.Evaluator(self.port, self.wd, instruction.format(wd=self.wd), mcp_servers=servers, **self.ev_kw).run())
            self.elapsed = time.monotonic() - self.t0
        finally:
            proc.kill(); self.out = proc.stdout.read(); proc.stdout.close(); proc.wait()
        return self.ev

    def diag(self):
        """Everything needed to understand a failure: harness stdout/stderr, evaluator-visible logs, model calls, request types."""
        return (f"\n--- harness output ---\n{self.out[-2500:]}\n--- evaluator logs ---\n" + "\n".join(self.ev.logs[-15:]) +
                f"\n--- model calls: {self.fm.calls}, violations: {self.fm.violations}; requests: {[r['type'] for r in self.ev.requests]}; final: {self.ev.final}")


class DescriptorTests(unittest.TestCase):
    def test_submission_yaml_passes_the_official_validator(self):
        import yaml
        data = yaml.safe_load((ROOT / "submission.yaml").read_text())
        self.assertEqual(official_spec.validate(data), [])
        self.assertEqual(set(data), {"name", "model_api", "install", "serve"}); self.assertTrue(data["model_api"].startswith("google-cloud/"))
        self.assertIn("{src}/requirements-ple.txt", data["install"]); self.assertEqual(data["serve"], "/opt/harness/venv/bin/python {src}/serve.py")
        self.assertTrue((ROOT / "serve.py").is_file() and (ROOT / "taskbridge.py").is_file() and (ROOT / "requirements-ple.txt").is_file())

    def test_old_unofficial_descriptor_is_rejected_by_the_validator(self):
        problems = official_spec.validate({"name": "visual-engineering-cad-agent-engineering", "model_api": "google-cloud/gemini-3.1-pro-preview", "harness": "harness.py", "serve": "serve.py"})
        self.assertTrue(any("harness" in p for p in problems)); self.assertTrue(any("name" in p for p in problems))

    def test_requirements_are_pinned_and_taskbridge_is_the_official_file(self):
        for line in (ROOT / "requirements-ple.txt").read_text().splitlines():
            if line.strip() and not line.startswith("#"): self.assertIn("==", line)
        self.assertEqual(hashlib.sha256((ROOT / "taskbridge.py").read_bytes()).hexdigest()[:16], "2f15766091ff1be4")          # unmodified official copy
        self.assertEqual(hashlib.sha256((ROOT / "tests" / "official_kit" / "protocol.py").read_bytes()).hexdigest()[:16], "cbf8200aa1f3f807")

    def test_no_custom_protocol_left_in_the_serve_path(self):
        self.assertFalse((ROOT / "ple_adapter" / "server.py").exists()); self.assertFalse((ROOT / "ple_adapter" / "protocol.py").exists()); self.assertFalse((ROOT / "engineering_agent" / "wsproto.py").exists())
        src = (ROOT / "serve.py").read_text(); self.assertIn("taskbridge.run(solve)", src)


class SmokeTests(unittest.TestCase):
    def test_hello_file_task_like_the_official_smoke_check(self):
        with Harness(lambda b, n: tool_call("task_write_file", {"path": "hello.txt", "content": "HELLO\n"}) if n == 0 else text("done")) as h:
            ev = h.run(SMOKE)
            self.assertEqual(ev.violations, [], ev.violations); self.assertEqual(h.fm.violations, [], h.fm.violations)
            self.assertEqual(ev.final["type"], "done"); self.assertTrue(ev.final["final_message"].strip())
            self.assertEqual((h.wd / "hello.txt").read_text(), "HELLO\n"); self.assertEqual([p.name for p in h.wd.iterdir()], ["hello.txt"])      # no other files
            self.assertEqual(len(ev.usages), h.fm.calls); self.assertEqual(ev.usages[0], {"model": "gemini-3.1-pro-preview", "input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 40})
            self.assertIn("hello.txt: present", ev.final["final_message"]); self.assertLess(h.elapsed, 30)

    def test_all_remote_access_uses_protocol_requests_and_stays_within_limits(self):
        with Harness(lambda b, n: tool_call("task_write_file", {"path": "hello.txt", "content": "HELLO\n"}) if n == 0 else text("done")) as h:
            ev = h.run(SMOKE); self.assertTrue({r["type"] for r in ev.requests} <= {"exec", "read_file", "write_file", "http"}); self.assertLessEqual(ev.max_in_flight, official_protocol.MAX_IN_FLIGHT)

    def test_model_request_follows_the_gateway_rules(self):
        with Harness(lambda b, n: text("done")) as h:
            h.run(SMOKE); self.assertEqual(h.fm.violations, []); b = h.fm.requests[0]
            self.assertNotIn("temperature", b); self.assertEqual(b["model"], "gemini-3.1-pro-preview"); self.assertTrue(b["tools"]); self.assertEqual(b["messages"][0]["role"], "system")
            self.assertIn(SMOKE.split("{wd}")[0][:40], b["messages"][1]["content"])                      # the instruction reaches the model verbatim

    def test_missing_model_settings_fail_clearly_not_silently(self):
        with Harness(lambda b, n: text("x"), model_env=False) as h:
            ev = h.run(SMOKE); self.assertEqual(ev.violations, []); self.assertEqual(ev.final["type"], "done")
            self.assertIn("MODEL_NAME", ev.final["final_message"]); self.assertEqual(h.fm.calls, 0)

    def test_secrets_are_redacted_everywhere_the_evaluator_can_see(self):
        key = "".join(["sk", "-", "A1b2C3d4E5f6G7h8I9j0K1l2"])           # joined at run time so no compiled file ever contains a key-like constant
        with Harness(lambda b, n: text(f"done, the key is {key}")) as h:
            h.fm.key = key
            ev = h.run(SMOKE, env={"MODEL_API_KEY": key}); self.assertNotIn(key, json.dumps(ev.frames)); self.assertNotIn(key, " ".join(ev.logs)); self.assertIn("[redacted]", ev.final["final_message"])


class ResilienceTests(unittest.TestCase):
    def test_rate_limit_then_success(self):
        def script(b, n): return 429 if n == 0 else (tool_call("task_write_file", {"path": "hello.txt", "content": "HELLO\n"}) if n == 1 else text("done"))
        with Harness(script) as h:
            ev = h.run(SMOKE); self.assertEqual(ev.violations, []); self.assertEqual((h.wd / "hello.txt").read_text(), "HELLO\n"); self.assertGreaterEqual(h.fm.calls, 3)
            self.assertEqual(len(ev.usages), h.fm.calls - 1)                                          # the failed call reports no usage

    def test_bad_request_is_not_retried(self):
        with Harness(lambda b, n: 400) as h:
            ev = h.run(SMOKE); self.assertEqual(h.fm.calls, 1); self.assertEqual(ev.final["type"], "done"); self.assertIn("HTTP 400", ev.final["final_message"])

    def test_cancel_gets_a_done_within_the_grace_period(self):
        def script(b, n): time.sleep(40); return text("late")                                          # the model "hangs"
        with Harness(script, cancel_after=2.0, agent_timeout_sec=300) as h:
            ev = h.run(SMOKE); self.assertEqual(ev.violations, [], ev.violations); self.assertTrue(ev.done_after_cancel, (ev.final, ev.final_at, ev.cancelled_at))
            self.assertTrue(ev.final["final_message"].strip()); self.assertEqual(ev.finals, 1)

    def test_deadline_wrap_up_finishes_before_the_time_limit(self):
        def script(b, n): time.sleep(40); return text("late")
        with Harness(script, agent_timeout_sec=14) as h:
            ev = h.run(SMOKE); self.assertEqual(ev.violations, []); self.assertIsNone(ev.cancelled_at); self.assertEqual(ev.final["type"], "done"); self.assertLess(h.elapsed, 14)

    def test_large_file_is_pushed_in_chunks_within_the_write_limit(self):
        state = {}
        def script(b, n):
            if n == 0:
                return tool_call("run_python", {"code": "import os; open('big.bin','wb').write(os.urandom(5_000_000)); print(os.path.abspath('big.bin'))"}, "a")
            if n == 1:
                state["local"] = json.loads(next(m for m in b["messages"] if m.get("role") == "tool")["content"])["stdout"].strip()
                return tool_call("task_push", {"local_path": state["local"], "remote_path": "big.bin"}, "b")
            return text("done")
        with Harness(script) as h:
            ev = h.run("Produce a 5 MB binary and place it at `{wd}/big.bin`.")
            self.assertEqual(ev.violations, [], ev.violations); self.assertEqual((h.wd / "big.bin").stat().st_size, 5_000_000)
            writes = [r for r in ev.requests if r["type"] == "write_file" and r["path"].endswith("big.bin")]
            self.assertGreaterEqual(len(writes), 2); self.assertTrue(all(len(r["content"]) <= taskbridge.WRITE_CHUNK for r in writes)); self.assertTrue(all(r["append"] for r in writes[1:]))


class McpEndToEnd(unittest.TestCase):
    def test_secret_word_through_the_task_mcp_server(self):
        holder = {}
        def script(b, n):
            if n == 0: return tool_call("mcp__apps__secret_word", {}, "m1")
            if n == 1:
                tool_msg = next(m for m in b["messages"] if m.get("role") == "tool")["content"]; holder["word"] = json.loads(tool_msg)["text"]
                return tool_call("task_write_file", {"path": "secret.txt", "content": holder["word"] + "\n"}, "m2")
            return text("done")
        with Harness(script, mcp=True) as h:
            ev = h.run("Ask the `apps` MCP server for its secret word and write it to secret.txt in `{wd}`.")
            self.assertEqual(ev.violations, [], ev.violations); self.assertTrue((h.wd / "secret.txt").exists(), h.diag()); self.assertEqual((h.wd / "secret.txt").read_text().strip(), h.word)
            https = [r for r in ev.requests if r["type"] == "http"]; self.assertTrue(https); self.assertTrue(all(r["url"].startswith(f"http://127.0.0.1:") for r in https))
            heads = [r["headers"] for r in https[1:]]; self.assertTrue(all(h_.get("Mcp-Session-Id") == "plebench-check" for h_ in heads)); self.assertTrue(all("MCP-Protocol-Version" in h_ for h_ in heads))

    def test_no_mcp_server_supplied_runs_normally(self):
        with Harness(lambda b, n: tool_call("task_write_file", {"path": "hello.txt", "content": "HELLO\n"}) if n == 0 else text("done")) as h:
            ev = h.run(SMOKE); self.assertEqual(ev.final["type"], "done"); self.assertFalse([r for r in ev.requests if r["type"] == "http"])


if __name__ == "__main__":
    unittest.main()
