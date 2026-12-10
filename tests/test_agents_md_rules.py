"""Regression tests for the rules in the competition's AGENTS.md that the earlier versions broke or did not demonstrate.

HOW IT WORKS: each class is one rule - (1) never log/retain task content, (2) stop in-flight model calls immediately on cancel and honour the
egress proxy, (3) use the task's own limits, (4) read files over 10 MB in parts, (5) the protocol-level scenarios the release plan lists (read input /
write nested report, CAD staging, MCP, unsupported input, cancel during a command), (6) the official key scanner finds nothing.
Everything runs the real serve.py against the emulated evaluator (see tests/official_evaluator.py); the official kit's own Docker checks still
have to be run by the participant.
"""
import hashlib
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

import official_evaluator as oe  # noqa: F401
from engineering_agent.core.model import model_to_dict
from engineering_agent.examples import demo_model
from fake_model import text, tool_call
from ple_adapter import model_client
from ple_adapter.deadline import CancelledError, CancelToken, Deadline, Guard
from ple_adapter.model_client import ResilientLLM
from test_ple_official import SMOKE, Harness

MARK = "CONFIDENTIAL-MARKER-7731"


class NoTaskContentInLogs(unittest.TestCase):
    """AGENTS.md section 1: never log or retain copies of task content."""

    def test_file_contents_and_command_output_never_reach_the_evaluator_log(self):
        def script(b, n):
            if n == 0: return tool_call("task_read_file", {"path": "input.csv"}, "r")
            if n == 1: return tool_call("task_bash", {"command": f"echo {MARK}-from-command"}, "b")
            if n == 2: return tool_call("task_write_file", {"path": "out/report.md", "content": "# Report\nthe analysis is complete\n"}, "w")
            return text("done")
        with Harness(script) as h:
            (h.wd / "input.csv").write_text(f"name,value\nsecret,{MARK}\n")
            ev = h.run("Read input.csv in `{wd}` and write a short report to `{wd}/out/report.md`.")
            self.assertEqual(ev.violations, [], ev.violations); self.assertTrue((h.wd / "out" / "report.md").exists(), h.diag())
            every_log = "\n".join(ev.logs) + "\n" + h.out
            self.assertNotIn(MARK, every_log); self.assertTrue(ev.logs)                    # something is logged (status/size lines) - but never content
            self.assertFalse(any(str(h.wd) in l for l in ev.logs), "a log line contains a task path")

    def test_scratch_workspace_is_removed_after_the_task(self):
        with Harness(lambda b, n: tool_call("task_write_file", {"path": "hello.txt", "content": "HELLO\n"}) if n == 0 else text("done")) as h:
            (h.wd / "m.json").write_text(json.dumps(model_to_dict(demo_model())))
            h.run("Check the model in `{wd}` for clashes and write `{wd}/hello.txt`.")
            left = [p for p in Path(h.tmp.name).rglob("ple_ws_*")]
            self.assertEqual(left, [], f"scratch copies of task files were retained: {left}")


class CancelStopsModelCallsAndProxyIsHonoured(unittest.TestCase):
    def test_cancel_closes_the_in_flight_model_connection_immediately(self):
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1); port = srv.getsockname()[1]; seen = {}
        def serve():
            c, _ = srv.accept(); c.settimeout(10); buf = b""
            while b"\r\n\r\n" not in buf: buf += c.recv(4096)
            head, _, rest = buf.partition(b"\r\n\r\n"); need = int(re.search(rb"(?i)content-length:\s*(\d+)", head).group(1))
            while len(rest) < need: rest += c.recv(4096)                 # the whole request, body included
            seen["request_arrived"] = True
            try: seen["after_cancel"] = c.recv(1)                  # b"" == the client closed the connection
            except OSError: seen["after_cancel"] = b""
        threading.Thread(target=serve, daemon=True).start()
        token = CancelToken(); guard = Guard(Deadline(600), token)
        llm = ResilientLLM(guard, env={"MODEL_NAME": "m", "MODEL_BASE_URL": f"http://127.0.0.1:{port}/v1", "MODEL_API_KEY": "k"})
        outcome = {}
        def call():
            t = time.monotonic()
            try: llm.chat([{"role": "user", "content": "x"}])
            except CancelledError: outcome["cancelled_after"] = time.monotonic() - t
        th = threading.Thread(target=call); th.start(); time.sleep(0.6); token.cancel("evaluator cancelled"); th.join(5)
        self.assertFalse(th.is_alive()); self.assertLess(outcome["cancelled_after"], 1.5)           # returned right after the cancel, not after the model answered
        time.sleep(0.3); self.assertTrue(seen.get("request_arrived")); self.assertEqual(seen.get("after_cancel"), b"", "the model connection was left open")
        srv.close()

    def test_model_requests_go_through_the_egress_proxy(self):
        proxy = socket.socket(); proxy.bind(("127.0.0.1", 0)); proxy.listen(1); pport = proxy.getsockname()[1]; got = {}
        def serve():
            c, _ = proxy.accept(); c.settimeout(5); data = c.recv(65536); got["first_line"] = data.split(b"\r\n")[0].decode()
            body = json.dumps({"choices": [{"message": {"role": "assistant", "content": "via proxy"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body); c.close()
        threading.Thread(target=serve, daemon=True).start()
        saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")}
        os.environ.update({"HTTP_PROXY": f"http://127.0.0.1:{pport}", "http_proxy": f"http://127.0.0.1:{pport}"}); os.environ.pop("NO_PROXY", None); os.environ.pop("no_proxy", None)
        try:
            llm = ResilientLLM(env={"MODEL_NAME": "m", "MODEL_BASE_URL": "http://model.gateway.invalid/v1", "MODEL_API_KEY": "k"})
            self.assertEqual(llm.chat([{"role": "user", "content": "x"}])["content"], "via proxy")
        finally:
            for k, v in saved.items():
                os.environ.pop(k, None)
                if v is not None: os.environ[k] = v
            proxy.close()
        self.assertTrue(got["first_line"].startswith("POST http://model.gateway.invalid/v1/chat/completions"), got)      # the proxy, not a direct connection, carried it


class TaskLimitsAreHonoured(unittest.TestCase):
    def test_exec_timeout_comes_from_the_task_limits(self):
        def script(b, n): return tool_call("task_bash", {"command": "echo hi", "timeout_sec": 500}, "x") if n == 0 else text("done")
        with Harness(script, limits={"exec_timeout_sec": 7}) as h:
            ev = h.run("Run `echo hi` in `{wd}` and write nothing.")
            execs = [r for r in ev.requests if r["type"] == "exec" and "echo hi" in r["command"]]
            self.assertTrue(execs); self.assertLessEqual(max(r["timeout_sec"] for r in execs), 7)          # not the hard-coded 600


class LargeFilesAreReadInParts(unittest.TestCase):
    def test_file_over_10_mb_is_fetched_intact_through_exec_slices(self):
        data = os.urandom(12_345_678)
        def script(b, n):
            if n == 0: return tool_call("task_fetch", {"path": "big.bin"}, "f")
            if n == 1:
                local = json.loads(next(m for m in b["messages"] if m.get("role") == "tool")["content"])["local_path"]
                return tool_call("run_python", {"code": f"import hashlib;print(hashlib.sha256(open({local!r},'rb').read()).hexdigest())"}, "h")
            return text("done")
        with Harness(script) as h:
            (h.wd / "big.bin").write_bytes(data)
            ev = h.run("Fetch `{wd}/big.bin` and report its checksum.")
            self.assertEqual(ev.violations, [], ev.violations)
            reads = [r for r in ev.requests if r["type"] == "read_file"]; slices = [r for r in ev.requests if r["type"] == "exec" and "dd if=" in r["command"]]
            self.assertTrue(reads); self.assertGreater(len(slices), 150)                                    # 12.3 MB / 60 KB slices
            tool_out = [m["content"] for m in h.fm.requests[-1]["messages"] if m.get("role") == "tool"][-1]
            self.assertIn(hashlib.sha256(data).hexdigest(), tool_out)                                       # byte-exact


class ReleasePlanScenarios(unittest.TestCase):
    """Stage D of the release plan, through the real protocol."""

    def test_read_input_and_write_report_to_a_nested_path(self):
        def script(b, n):
            if n == 0: return tool_call("task_read_file", {"path": "loads.csv"}, "r")
            if n == 1: return tool_call("task_write_file", {"path": "results/deep/report.md", "content": "# Load report\nTotal = 30 kN\n"}, "w")
            return text("Report written.")
        with Harness(script) as h:
            (h.wd / "loads.csv").write_text("member,kN\nB1,10\nB2,20\n")
            ev = h.run("Sum the loads in `{wd}/loads.csv` and write the report to `{wd}/results/deep/report.md`.")
            self.assertEqual(ev.violations, [], ev.violations); self.assertEqual((h.wd / "results" / "deep" / "report.md").read_text(), "# Load report\nTotal = 30 kN\n")
            self.assertIn("report.md: present", ev.final["final_message"]); self.assertEqual(sorted(p.name for p in h.wd.iterdir()), ["loads.csv", "results"])

    def test_cad_model_staging_runs_the_engineering_core_and_reports_the_real_clash(self):
        with Harness(lambda b, n: text("done")) as h:
            (h.wd / "plant.json").write_text(json.dumps(model_to_dict(demo_model())))
            ev = h.run("Check the 3D model `{wd}/plant.json` for clashes and write the findings to `{wd}/out/clash_report.md`.")
            rep = (h.wd / "out" / "clash_report.md").read_text()
            self.assertIn("B1", rep); self.assertIn("D1", rep); self.assertIn("GEOMETRIC_CLASH", rep)       # produced by the unchanged spatial engine
            self.assertIn("clash_report.md: present", ev.final["final_message"]); self.assertEqual(ev.violations, [])

    def test_unsupported_input_is_reported_honestly_not_fabricated(self):
        with Harness(lambda b, n: text("I could not interpret the DWG file.")) as h:
            (h.wd / "plan.dwg").write_bytes(b"AC1027\x00\x01\x02binary")
            ev = h.run("Review `{wd}/plan.dwg` and write a summary to `{wd}/summary.md`.")
            self.assertEqual(ev.violations, []); self.assertEqual(ev.final["type"], "done")
            self.assertFalse((h.wd / "summary.md").exists()); self.assertIn("NOT delivered", ev.final["final_message"])

    def test_cancel_while_a_container_command_is_running(self):
        def script(b, n): return tool_call("task_bash", {"command": "sleep 60", "timeout_sec": 600}, "s") if n == 0 else text("never")
        with Harness(script, cancel_after=3.0, agent_timeout_sec=300) as h:
            ev = h.run("Run a long command in `{wd}`.")
            self.assertEqual(ev.violations, [], ev.violations); self.assertTrue(ev.done_after_cancel, (ev.final, ev.final_at, ev.cancelled_at)); self.assertEqual(ev.finals, 1)


class OfficialKeyScanner(unittest.TestCase):
    """The kit's `files` stage fails an entry that contains a key-like string; this applies its exact rule to every file here."""
    KEY_RE = re.compile(rb"(?<![A-Za-z0-9])(?:(?P<prefix>sk-(?:ant-|proj-)?|AIza|gh[pousr]_|hf_|xox[baprs]-)(?P<body>[A-Za-z0-9_-]{20,4000})|-----BEGIN [A-Z ]{0,64}PRIVATE KEY-----)")

    def test_no_file_contains_a_generated_looking_key(self):
        hits = []
        for p in ROOT.rglob("*"):
            if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts:      # bytecode caches are never committed (.gitignore)
                for m in self.KEY_RE.finditer(p.read_bytes()):
                    b = m["body"]
                    if b is None or (re.search(rb"[A-Z]", b) and re.search(rb"[a-z]", b) and re.search(rb"[0-9]", b)):
                        hits.append(f"{p.relative_to(ROOT)}: {m.group(0)[:10]!r}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
