"""Component tests for ple_adapter (no sockets except a local fake model): context, deadlines, planner, workspace, deliverables,
model client, MCP client, runner. The official-protocol end-to-end tests live in tests/test_ple_official.py.
"""
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

from engineering_agent.agent.context import trim_messages
from engineering_agent.core.model import export_ifc, model_to_dict
from engineering_agent.examples import demo_model
from fake_model import FakeModel, text, tool_call
from ple_adapter import deliverables as D
from ple_adapter import mcp, model_client
from ple_adapter.deadline import CancelledError, CancelToken, Deadline, DeadlineExceeded, Guard
from ple_adapter.model_client import ModelConfigError, ModelError, ResilientLLM, clean_message, marked, model_config
from ple_adapter.planner import plan_task
from ple_adapter.remote import LocalDirEnv, RemoteError
from ple_adapter.runner import Hooks, TaskRunner
from ple_adapter.task_context import PathError, TaskContext
from ple_adapter.task_tools import add_task_tools
from ple_adapter.workspace import Workspace, safe_rel
from official_evaluator import start_mcp_stub


class FakeClock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


class ScriptedLLM:
    available = True
    def __init__(self, script): self.script, self.seen, self.calls = list(script), [], 0
    def chat(self, messages, tools=None, temperature=None):
        self.seen.append(messages); self.calls += 1
        return self.script.pop(0) if self.script else text("done")
    def usage(self): return {"calls": self.calls}


class ContextTests(unittest.TestCase):
    def test_resolve_against_workdir(self):
        c = TaskContext("x", "/app")
        self.assertEqual(c.resolve("out/a.md"), "/app/out/a.md"); self.assertEqual(c.resolve("/x/./y/../z"), "/x/z"); self.assertEqual(c.resolve("../etc"), "/etc")
        for bad in ("", "   ", "a\x00b"):
            with self.assertRaises(PathError): c.resolve(bad)

    def test_from_session_copies_official_fields(self):
        class S:
            instruction, workdir, mcp_servers = "do it", "/app", [{"name": "apps", "url": "http://127.0.0.1:8000/mcp/"}]
            limits = {"agent_timeout_sec": 600, "exec_timeout_sec": 600, "max_output_bytes": 100000, "max_write_bytes": 10000000, "junk": 1}
            task = {"session": "s1", "protocol": 1}
            time_left = staticmethod(lambda: 590.0)
        c = TaskContext.from_session(S()); self.assertEqual((c.session_id, c.protocol, c.budget_s(), c.mcp_servers[0]["name"]), ("s1", 1, 590.0, "apps")); self.assertNotIn("junk", c.limits)
        self.assertEqual(TaskContext("x").budget_s(), 6 * 3600.0)              # no limit declared -> competition maximum


class DeadlineTests(unittest.TestCase):
    def test_reserve_and_can_start(self):
        c = FakeClock(); d = Deadline(1000, reserve_s=100, clock=c)
        self.assertEqual(d.usable_remaining(), 900); self.assertTrue(d.can_start(800)); self.assertFalse(d.can_start(950))
        c.t += 850; self.assertAlmostEqual(d.timeout_for(500), 50)
        c.t += 60; self.assertTrue(d.in_reserve()); self.assertFalse(d.expired())
        with self.assertRaises(DeadlineExceeded): d.check()
        d.check(final_stage=True)
        c.t += 100
        with self.assertRaises(DeadlineExceeded): d.check(final_stage=True)

    def test_default_reserve_scales(self):
        self.assertEqual(Deadline(21600).reserve_s, 240); self.assertEqual(Deadline(600).reserve_s, 48); self.assertAlmostEqual(Deadline(12).reserve_s, 4)

    def test_cancel(self):
        t = CancelToken(); t.cancel("x")
        with self.assertRaises(CancelledError): t.raise_if_cancelled()
        self.assertTrue(Guard(Deadline(100), t).should_stop())


class PlannerTests(unittest.TestCase):
    def test_plan_and_pipeline_choice(self):
        p = plan_task("Design the roof deck per ASCE 7-16. Deflection must not exceed L/240 in mm. Write the memo to /out/memo.pdf and \"/out/load schedule.xlsx\", plus solution.py.", ["/in/spec.pdf"])
        self.assertEqual((p.discipline, p.pipeline), ("STRUCTURAL", "calc_report")); self.assertEqual([d["path"] for d in p.deliverables], ["/out/memo.pdf", "/out/load schedule.xlsx", "solution.py"])
        self.assertIn("ASCE 7-16", p.standards)
        self.assertEqual(plan_task("check clashes between ducts and beams", ["/in/m.ifc"]).pipeline, "cad3d")
        self.assertEqual(plan_task("compute the voltage drop of 32 feeders", ["/in/feeders.xlsx"]).pipeline, "calc_report")
        self.assertEqual(plan_task("save a clash-free model to /out/b.ifc", []).pipeline, "ifc_generate")

    def test_smoke_instruction_yields_relative_deliverable(self):
        p = plan_task("Create a file named `hello.txt` in the current working directory (`/app`) whose entire content is the single line:\n\nHELLO\n\nDo not create any other files.", [])
        self.assertEqual([d["path"] for d in p.deliverables], ["hello.txt"])
        self.assertEqual(TaskContext("x", "/app").resolve(p.deliverables[0]["path"]), "/app/hello.txt")

    def test_unknowns_are_reported_not_invented(self):
        p = plan_task("size the cables", []); self.assertEqual(p.standards, []); self.assertTrue(any("standard" in u for u in p.unknowns))


class WorkspaceTests(unittest.TestCase):
    def test_safe_rel_and_cleanup(self):
        for bad in ("../x", "/a/../../x", ""):
            with self.assertRaises(PathError): safe_rel(bad)
        ws = Workspace(); self.assertEqual(ws.local_for_input("/a/b.txt"), ws.inputs / "a" / "b.txt"); root = ws.root; ws.cleanup(); self.assertFalse(root.exists())


class TaskToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name); (self.root / "app").mkdir()
        self.env = LocalDirEnv(self.root); self.ctx = TaskContext("x", str(self.root / "app")); self.scratch = self.root / "scratch"; self.scratch.mkdir()
        from engineering_agent.agent.agent import EngineeringAgent
        from engineering_agent.agent.tools import Session
        self.agent = EngineeringAgent(Session(out_dir=self.scratch)); self.names = add_task_tools(self.agent.tools, self.env, self.ctx, self.scratch)
    def tearDown(self): self.tmp.cleanup()
    def call(self, n, **kw):
        out = self.agent.call_tool(n, kw)
        return json.loads(out) if out.startswith(("{", "[")) else out

    def test_write_read_append_list_bash_relative_paths(self):
        self.call("task_write_file", path="out/a.txt", content="hi\n"); self.call("task_write_file", path="out/a.txt", content="more\n", append=True)
        self.assertEqual((self.root / "app" / "out" / "a.txt").read_text(), "hi\nmore\n"); self.assertIn("hi", self.agent.call_tool("task_read_file", {"path": "out/a.txt"}))
        self.assertEqual(self.call("task_list_files", path=str(self.root / "app"))["count"], 1); self.assertIn("exit code 0", self.agent.call_tool("task_bash", {"command": "echo ok"}))
        self.assertIn("error", self.call("task_read_file", path="missing.txt"))

    def test_fetch_and_push_roundtrip_binary_and_confinement(self):
        (self.root / "app" / "m.bin").write_bytes(bytes(range(256)))
        f = self.call("task_fetch", path="m.bin"); self.assertEqual(Path(f["local_path"]).read_bytes(), bytes(range(256)))
        D.write_xlsx(self.scratch / "s.xlsx", {"S": [["a", 1]]})
        r = self.call("task_push", local_path=str(self.scratch / "s.xlsx"), remote_path="deliver/s.xlsx"); self.assertTrue(r["verified"])
        self.assertEqual((self.root / "app" / "deliver" / "s.xlsx").read_bytes(), (self.scratch / "s.xlsx").read_bytes())
        (self.root / "secret.txt").write_text("x"); self.assertIn("error", self.call("task_push", local_path=str(self.root / "secret.txt"), remote_path="x"))
        self.assertIn("error", self.call("task_write_file", path="x", content="a\x00b"))

    def test_local_tools_are_labelled(self):
        self.assertTrue(self.agent.tools["read_file"].description.startswith("[local scratch]")); self.assertIn("analyse_model", self.agent.tools)   # core tools untouched


class DeliverableTests(unittest.TestCase):
    def setUp(self): self.tmp = tempfile.TemporaryDirectory(); self.d = Path(self.tmp.name)
    def tearDown(self): self.tmp.cleanup()

    def _write_all(self):
        D.write_pdf(self.d / "a.pdf", "Memo", [f"line {i}" for i in range(120)]); D.write_docx(self.d / "a.docx", "Memo", ["# Intro", "Text & <markup>"])
        D.write_xlsx(self.d / "a.xlsx", {"S": [["a", 1], ["=A1&B1", 2.5, True]]}); D.write_csv(self.d / "a.csv", [[1, 2], [3, 4]], ["x", "y"])
        D.write_json(self.d / "a.json", {"a": 1}); D.write_dxf(self.d / "a.dxf", demo_model()); D.write_text(self.d / "a.md", "# hi"); D.write_text(self.d / "a.py", "x = 1\n")

    def test_every_writer_roundtrips_through_its_validator(self):
        self._write_all()
        for fmt in ("pdf", "docx", "xlsx", "csv", "json", "dxf", "md", "py"):
            ok, errs, det = D.validate_file(self.d / f"a.{fmt}", fmt); self.assertTrue(ok, f"{fmt}: {errs}")
        self.assertEqual(D.validate_file(self.d / "a.pdf", "pdf")[2]["pages"], 3)

    def test_builtin_checkers_work_without_optional_libs(self):
        self._write_all(); saved = {m: sys.modules.get(m) for m in ("pypdf", "openpyxl", "docx")}
        for m in saved: sys.modules[m] = None
        try:
            for fmt in ("pdf", "docx", "xlsx"):
                ok, errs, det = D.validate_file(self.d / f"a.{fmt}", fmt); self.assertTrue(ok, f"{fmt}: {errs}"); self.assertIn(det["checker"], ("builtin", "zip+xml"))
        finally:
            for m, v in saved.items():
                if v is None: sys.modules.pop(m, None)
                else: sys.modules[m] = v

    def test_invalid_files_detected(self):
        (self.d / "bad.pdf").write_bytes(b"%PDF-1.4 junk"); (self.d / "bad.docx").write_bytes(b"not a zip"); (self.d / "bad.xlsx").write_bytes(b"PK\x03\x04junk")
        (self.d / "bad.csv").write_text("a,b\n1\n"); (self.d / "bad.json").write_text("{oops"); (self.d / "bad.dxf").write_text("0\nSECTION\n2\nENTITIES\n")
        (self.d / "empty.md").write_text(""); (self.d / "bad.py").write_text("def (:\n"); (self.d / "bad.png").write_bytes(b"nope")
        for fmt, f in (("pdf", "bad.pdf"), ("docx", "bad.docx"), ("xlsx", "bad.xlsx"), ("csv", "bad.csv"), ("json", "bad.json"), ("dxf", "bad.dxf"), ("md", "empty.md"), ("py", "bad.py"), ("png", "bad.png")):
            self.assertFalse(D.validate_file(self.d / f, fmt)[0], f)
        self.assertFalse(D.validate_file(self.d / "missing.pdf", "pdf")[0]); self.assertFalse(D.validate_file(self.d / "bad.csv", "weird")[0])

    def test_ifc_valid_when_clash_free_and_invalid_when_clashing(self):
        from engineering_agent.core.geometry import AABB, BoxShape
        from engineering_agent.core.model import CadModel, CadObject
        ok_model = CadModel("m", [CadObject("A", "a", "beam", shape=BoxShape(AABB((0, 0, 0), (1000, 200, 200)))), CadObject("B", "b", "beam", shape=BoxShape(AABB((0, 2000, 0), (1000, 2200, 200))))])
        export_ifc(ok_model, self.d / "ok.ifc"); ok, errs, det = D.validate_ifc(self.d / "ok.ifc"); self.assertTrue(ok, errs); self.assertFalse(det["ifcopenshell_validated"])
        export_ifc(demo_model(), self.d / "clash.ifc"); ok, errs, det = D.validate_ifc(self.d / "clash.ifc"); self.assertFalse(ok); self.assertGreaterEqual(det["hard_clashes"], 1)

    def test_step_honesty_and_manifest(self):
        self.assertFalse(D.FORMATS["step"]["write"])
        m = D.DeliveryManifest(); (self.d / "m.step").write_text("ISO-10303-21;\nDATA;\n#1=CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;\nEND-ISO-10303-21;")
        e = D.record(m, "/out/m.step", "step", self.d / "m.step"); self.assertIn("structural check only", e.details["note"])
        e2 = D.record(m, "/out/none.pdf", "pdf", self.d / "none.pdf"); self.assertEqual((e2.write_status, e2.validation_status), ("NOT_WRITTEN", "NOT_VALIDATED")); self.assertFalse(m.all_ok())


ORIG_URLOPEN = model_client.urllib.request.urlopen      # restored after every test so a fake never leaks into other test modules


class Err(urllib.error.HTTPError):
    def __init__(self, code, retry_after=None, body=b'{"error":"x"}'):
        super().__init__("http://x", code, "err", {"Retry-After": retry_after} if retry_after else {}, io.BytesIO(body))


class ModelClientTests(unittest.TestCase):
    ENV = {"MODEL_NAME": "gemini-3.1-pro-preview", "MODEL_BASE_URL": "http://proxy.local/v1", "MODEL_API_KEY": "k-test"}

    def setUp(self): self.slept = []; self.usage = []
    def tearDown(self): model_client.urllib.request.urlopen = ORIG_URLOPEN

    def _llm(self, outcomes, guard=None, **kw):
        llm = ResilientLLM(guard, on_usage=lambda *a: self.usage.append(a), env=self.ENV, sleep=self.slept.append, rng=__import__("random").Random(1), **kw)
        it = iter(outcomes); self.bodies = []
        class R(io.BytesIO):
            def __enter__(s): return s
            def __exit__(s, *a): pass
        def fake(req, timeout=0):
            self.bodies.append(json.loads(req.data)); o = next(it)
            if isinstance(o, Exception): raise o
            return R(json.dumps(o if isinstance(o, dict) and "choices" in o else {"choices": [{"message": {"role": "assistant", "content": o}}], "usage": {"prompt_tokens": 11, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 5}}}).encode())
        model_client.urllib.request.urlopen = fake
        return llm

    def test_config_comes_only_from_injected_env_and_fails_clearly(self):
        self.assertEqual(model_config(self.ENV)["name"], "gemini-3.1-pro-preview")
        with self.assertRaises(ModelConfigError) as cm: model_config({"MODEL_BASE_URL": "http://x/v1"})
        self.assertIn("MODEL_NAME", str(cm.exception)); self.assertIn("MODEL_API_KEY", str(cm.exception))
        with self.assertRaises(ModelConfigError): ResilientLLM(env={})
        src = (ROOT / "ple_adapter" / "model_client.py").read_text(); self.assertNotRegex(src, r"(sk-|AIza)[A-Za-z0-9_-]{10,}"); self.assertNotIn("gemini-3.1", src.replace("gemini-3.1-pro-preview` ", ""))  # no default model name in code

    def test_request_shape_usage_once_and_no_temperature(self):
        llm = self._llm(["ok"]); m = llm.chat([{"role": "user", "content": "hi"}], temperature=0.0)
        self.assertEqual(m["content"], "ok"); b = self.bodies[0]
        self.assertEqual((b["model"], b["max_completion_tokens"]), ("gemini-3.1-pro-preview", 32000)); self.assertNotIn("temperature", b); self.assertNotIn("reasoning_effort", b)
        self.assertEqual(self.usage, [("gemini-3.1-pro-preview", 11, 3, 5)])

    def test_retry_then_success_usage_reported_once(self):
        llm = self._llm([Err(429, "2"), Err(503), urllib.error.URLError("reset"), {"choices": []}, "ok"])
        self.assertEqual(llm.chat([{"role": "user", "content": "hi"}])["content"], "ok")
        self.assertEqual((llm.retries, llm.calls, len(self.usage)), (4, 1, 1)); self.assertEqual(self.slept[0], 2.0)        # failed attempts report nothing

    def test_no_retry_on_400_but_context_overflow_shortens_once(self):
        llm = self._llm([Err(400), "never"])
        with self.assertRaises(ModelError) as cm: llm.chat([{"role": "user", "content": "x"}])
        self.assertEqual((cm.exception.status, llm.retries, len(self.bodies)), (400, 0, 1)); self.assertEqual(self.usage, [])
        llm2 = self._llm([Err(400, body=b'{"error":"This model\'s maximum context length is exceeded"}'), "fine"])
        msgs = [{"role": "user", "content": "u"}, {"role": "assistant", "content": None, "tool_calls": [{"id": "c", "function": {"name": "t", "arguments": "{}"}}]}, {"role": "tool", "tool_call_id": "c", "content": "R" * 9000}]
        self.assertEqual(llm2.chat(msgs)["content"], "fine"); self.assertLess(len(self.bodies[1]["messages"][2]["content"]), 2000); self.assertEqual(len(self.bodies[1]["messages"]), 3)

    def test_attempts_bounded_and_deadline_cancel(self):
        llm = self._llm([Err(500)] * 10, max_attempts=3)
        with self.assertRaises(ModelError): llm.chat([{"role": "user", "content": "x"}])
        self.assertEqual(llm.retries, 2)
        c = FakeClock(); g = Guard(Deadline(100, reserve_s=95, clock=c)); llm = self._llm([Err(503)] * 5, guard=g, base_delay=30)
        with self.assertRaises(ModelError): llm.chat([{"role": "user", "content": "x"}])
        self.assertEqual(llm.retries, 0)
        c.t += 10
        with self.assertRaises(ModelError): llm.chat([{"role": "user", "content": "x"}])
        g2 = Guard(Deadline(1000)); g2.cancel.cancel()
        with self.assertRaises(CancelledError): self._llm(["x"], guard=g2).chat([{"role": "user", "content": "x"}])

    def test_claude_cache_marks_and_provider_extras_survive(self):
        out = marked([{"role": "system", "content": "S"}, {"role": "user", "content": "a"}, {"role": "user", "content": "b"}], "claude-opus-5-5")
        self.assertEqual(out[0]["content"][0]["cache_control"], {"type": "ephemeral"}); self.assertEqual(out[2]["content"][0]["cache_control"], {"type": "ephemeral"}); self.assertEqual(out[1]["content"], "a")
        self.assertEqual(marked([{"role": "user", "content": "a"}], "gemini-3.1-pro-preview")[0]["content"], "a")
        raw = {"role": "assistant", "content": None, "refusal": None, "tool_calls": [{"id": "c", "type": "function", "function": {"name": "t", "arguments": "{}"}, "extra_content": {"google": {"thought_signature": "SIG"}}}]}
        c = clean_message(raw); self.assertNotIn("content", c); self.assertNotIn("refusal", c); self.assertEqual(c["tool_calls"][0]["extra_content"]["google"]["thought_signature"], "SIG")

    def test_context_trim_keeps_tool_pairing(self):
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
        for i in range(10):
            msgs += [{"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}", "function": {"name": "t", "arguments": "{}"}}]}, {"role": "tool", "tool_call_id": f"c{i}", "content": "R" * 5000}]
        out = trim_messages(msgs, max_chars=20000, keep_last=4); self.assertEqual(len(out), len(msgs)); self.assertEqual(len(out[-1]["content"]), 5000); self.assertIn("shortened", out[3]["content"])


class McpComponentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.proc, self.word = start_mcp_stub(self.port)
        self.servers = [{"name": "apps", "url": f"http://127.0.0.1:{self.port}/mcp/", "transport": "streamable-http"}]
        self.env = LocalDirEnv(self.root, self.servers)
    def tearDown(self): self.proc.kill(); self.tmp.cleanup()

    def test_official_stub_lifecycle_headers_and_call(self):
        c = mcp.connect(self.servers[0], self.env, servers=self.servers)
        try:
            self.assertEqual([t["name"] for t in c.tools], ["secret_word"]); self.assertEqual(c.server_info["name"], "apps")
            self.assertEqual(c.t.headers.get("Mcp-Session-Id"), "plebench-check"); self.assertIn("MCP-Protocol-Version", c.t.headers)      # both kept for later requests
            r = c.call_tool("secret_word"); self.assertEqual((r["text"], r["is_error"]), (self.word, False))
            self.assertTrue(c.call_tool("nope")["is_error"])                                                                               # JSON-RPC error -> bounded result
        finally:
            c.close()

    def test_only_task_servers_and_no_stdio_or_direct_network(self):
        with self.assertRaises(mcp.McpError): mcp.connect({"name": "n", "url": "https://evil.example.com/mcp"}, self.env, servers=self.servers)
        with self.assertRaises(mcp.McpError): mcp.connect({"name": "n", "command": [sys.executable, "-c", "pass"]}, self.env)
        with self.assertRaises(mcp.McpError): mcp.connect(self.servers[0], None)
        self.assertTrue(mcp.mcp_allows(self.servers[0]["url"] + "x?y=1", self.servers)); self.assertFalse(mcp.mcp_allows(self.servers[0]["url"] + "../x", self.servers)); self.assertFalse(mcp.mcp_allows(self.servers[0]["url"].replace("/mcp/", "/mcpx/"), self.servers))

    def test_parse_messages_json_batch_and_sse(self):
        self.assertEqual(mcp.parse_messages('{"id":1}'), [{"id": 1}]); self.assertEqual(mcp.parse_messages('[{"id":1},{"id":2}]'), [{"id": 1}, {"id": 2}])
        self.assertEqual(mcp.parse_messages('event: message\ndata: {"id": 3}\n\n'), [{"id": 3}]); self.assertEqual(mcp.parse_messages("garbage"), [])

    def test_pagination_truncation_errors_and_meta_tools(self):
        class Env(LocalDirEnv):
            tools = [{"name": f"t{i}", "description": "tool %d " % i + "d" * 400, "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}}}} for i in range(300)]
            def http(s, method, url, headers=None, body=None, timeout=60):
                if method == "DELETE": return {"status": 200, "headers": {}, "body": b"", "truncated": False}
                m = json.loads(body)
                if "id" not in m: return {"status": 202, "headers": {}, "body": b"", "truncated": False}
                p = m.get("params") or {}
                if m["method"] == "initialize": res = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "big"}}
                elif m["method"] == "tools/list":
                    c = int(p.get("cursor") or 0); res = {"tools": s.tools[c:c + 100], **({"nextCursor": str(c + 100)} if c + 100 < 300 else {})}
                elif p.get("name") == "t1": res = {"content": [{"type": "text", "text": "A" * 50000}]}
                elif p.get("name") == "t2": res = {"isError": True, "content": [{"type": "text", "text": "boom"}]}
                else: res = {"content": [{"type": "text", "text": "ok"}]}
                return {"status": 200, "headers": {"Mcp-Session-Id": "s9"}, "body": json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}).encode(), "truncated": False}
        srv = [{"name": "big", "url": "http://127.0.0.1:1/mcp/"}]; env = Env(self.root, srv)
        c = mcp.connect(srv[0], env, save_dir=self.root / "saved", servers=srv)
        self.assertEqual(len(c.tools), 300)                                                     # 3 pages followed
        big = c.call_tool("t1"); self.assertTrue(big["truncated"]); self.assertEqual(len(Path(big["saved_path"]).read_text()), 50000); self.assertTrue(c.call_tool("t2")["is_error"])
        tools = {}; names = mcp.attach_mcp_tools(tools, c); self.assertEqual(names, ["mcp__big__search", "mcp__big__call"])      # 300 tools x ~500 B: not dumped into the context
        hit = tools["mcp__big__search"].fn(query="tool 7 ", limit=3); self.assertEqual(hit["total_tools"], 300); self.assertIn("inputSchema", hit["matches"][0])
        self.assertEqual(tools["mcp__big__call"].fn(tool="t5", arguments={})["text"], "ok"); self.assertTrue(tools["mcp__big__call"].fn(tool="zz")["is_error"])

    def test_small_catalogue_registered_with_exact_names_and_schemas(self):
        c = mcp.connect(self.servers[0], self.env, servers=self.servers); tools = {"existing": object()}
        try:
            names = mcp.attach_mcp_tools(tools, c); self.assertEqual(names, ["mcp__apps__secret_word"]); self.assertIn("existing", tools)
            self.assertEqual(tools[names[0]].fn()["text"], self.word)
        finally:
            c.close()

    def test_deadline_applies(self):
        fc = FakeClock(); c = mcp.connect(self.servers[0], self.env, guard=Guard(Deadline(100, reserve_s=0, clock=fc)), servers=self.servers)
        fc.t += 200
        with self.assertRaises(DeadlineExceeded): c.list_tools()
        c.close()


def cad_task(root: Path, name="task"):
    d = root / name; d.mkdir(parents=True, exist_ok=True)
    (d / "model.json").write_text(json.dumps(model_to_dict(demo_model()))); (d / ".git").mkdir(exist_ok=True)
    return d


class RunnerBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name); self.wd = cad_task(self.root); self.env = LocalDirEnv(self.root)
        self.ws_base = self.root / "ws"; self.ws_base.mkdir()
    def tearDown(self): self.tmp.cleanup()
    def runner(self, script=()):
        self.llm = ScriptedLLM(script); return TaskRunner(llm_factory=lambda g, u: self.llm, workspace_base=self.ws_base)
    def ctx(self, text_, **kw): return TaskContext(text_, str(self.wd), **kw)


class RunnerTests(RunnerBase):

    def test_synthesised_deliverables_from_real_analysis_at_exact_paths(self):
        outs = ["report.md", "report.pdf", "report.docx", "schedule.xlsx", "issues.csv", "result.json", "model.dxf"]
        text_ = "Check the plant room model for clashes and write " + ", ".join(f"{self.wd}/deliver/{o}" for o in outs) + f", and {self.wd}/deliver/needs.step"
        res = self.runner().run(self.ctx(text_), self.env, Guard(Deadline(600)))
        by = {Path(e.requested_path).name: e for e in res.manifest.entries}
        for o in outs:
            self.assertEqual((by[o].write_status, by[o].validation_status), ("WRITTEN_REMOTE", "VALID"), (o, by[o].errors))
        self.assertEqual(by["needs.step"].write_status, "UNSUPPORTED"); self.assertEqual(res.status, "partial"); self.assertEqual(res.plan["pipeline"], "cad3d")
        self.assertIn("Auto-generated", (self.wd / "deliver" / "report.md").read_text()); self.assertIn("NOT delivered (UNSUPPORTED)", res.final_message)

    def test_final_message_never_claims_missing_files(self):
        res = self.runner().run(self.ctx(f"size the cables and write {self.wd}/deliver/cables.xlsx"), self.env, Guard(Deadline(600)))
        e = res.manifest.entries[0]; self.assertEqual((e.write_status, e.validation_status), ("NOT_WRITTEN", "NOT_VALIDATED")); self.assertFalse((self.wd / "deliver" / "cables.xlsx").exists())
        self.assertIn("NOT delivered", res.final_message); self.assertNotIn("present", res.final_message)

    def test_ifc_with_clashes_is_reported_invalid_not_hidden(self):
        res = self.runner().run(self.ctx(f"Provide the model as {self.wd}/deliver/model.ifc"), self.env, Guard(Deadline(600)))
        e = res.manifest.entries[0]; self.assertEqual(e.validation_status, "INVALID"); self.assertIn("hard clash", " ".join(e.errors)); self.assertIn("INVALID", res.final_message)

    def test_agent_written_file_acceptance_stops_loop_and_usage_flows(self):
        path = self.wd / "deliver" / "note.md"
        r = self.runner([tool_call("task_write_file", {"path": str(path), "content": "# Findings\nAll checked."}, "a"), text("should not be needed"), text("final summary")])
        used, logs, finals = [], [], []
        res = r.run(self.ctx(f"Write the notes to {path}"), self.env, Guard(Deadline(600)), Hooks(logs.append, lambda *a: used.append(a), finals.append))
        self.assertEqual(path.read_text(), "# Findings\nAll checked."); self.assertEqual(res.status, "done"); self.assertTrue(res.manifest.all_ok())
        self.assertTrue(any("Do not start new work" in str(m.get("content")) for m in self.llm.seen[-1]))        # acceptance nudge
        self.assertTrue(any("plan:" in l for l in logs)); self.assertTrue(finals)

    def test_cancellation_preserves_state_and_skips_new_writes(self):
        g = Guard(Deadline(600)); g.cancel.cancel("evaluator cancelled")
        res = self.runner().run(self.ctx(f"Check clashes, write {self.wd}/deliver/r.md"), self.env, g)
        self.assertEqual(res.status, "cancelled"); self.assertFalse((self.wd / "deliver").exists())

    def test_deadline_in_reserve_skips_agent_and_reports_honestly(self):
        c = FakeClock(); g = Guard(Deadline(100, reserve_s=90, clock=c)); c.t += 20
        res = self.runner().run(self.ctx(f"Check clashes, write {self.wd}/deliver/r.md"), self.env, g)
        self.assertEqual(self.llm.calls, 0); self.assertEqual(res.status, "partial"); self.assertIn("no time left", " ".join(res.manifest.notes))
        self.assertEqual(res.manifest.entries[0].write_status, "NOT_WRITTEN"); self.assertIn("NOT delivered", res.final_message)      # nothing real to create it from -> honest

    def test_unsafe_relative_deliverable_cannot_escape_task_root(self):
        res = self.runner().run(self.ctx("write ../../../etc/evil.md please"), self.env, Guard(Deadline(600)))
        self.assertFalse(Path("/etc/evil.md").exists())

    def test_mcp_failure_is_nonfatal_and_model_config_error_is_reported(self):
        ctx = self.ctx(f"Check the model for clashes, write {self.wd}/deliver/r.md", mcp_servers=[{"name": "bad", "url": "http://127.0.0.1:9/mcp/"}])
        res = self.runner().run(ctx, self.env, Guard(Deadline(600))); self.assertTrue(any("MCP server bad unavailable" in e for e in res.errors)); self.assertEqual(res.manifest.entries[0].validation_status, "VALID")
        env0 = {k: os.environ.pop(k) for k in ("MODEL_NAME", "MODEL_BASE_URL", "MODEL_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_KEY") if k in os.environ}
        try:
            os.environ["MODEL_BASE_URL"] = "http://127.0.0.1:9/v1"                                     # partly configured -> must say what is missing
            res2 = TaskRunner(workspace_base=self.ws_base).run(self.ctx("Check clashes, write " + f"{self.wd}/deliver/q.md"), self.env, Guard(Deadline(600)))
            self.assertTrue(any("MODEL_NAME" in e for e in res2.errors)); self.assertIn("MODEL_NAME", res2.final_message)
        finally:
            os.environ.pop("MODEL_BASE_URL", None); os.environ.update(env0)


class ModelFailureTests(RunnerBase):
    """Regression: a failing model path must be REPORTED, never answered with the offline demo router, and cancellation must propagate."""
    def _failing(self, exc):
        class Boom(ScriptedLLM):
            def chat(s, *a, **k): raise exc
        self.llm = Boom([]); return TaskRunner(llm_factory=lambda g, u: self.llm, workspace_base=self.ws_base)

    def test_model_error_is_reported_without_demo_router_text(self):
        res = self._failing(ModelError("HTTP 400: bad request", 400)).run(self.ctx(f"write {self.wd}/hello.txt"), self.env, Guard(Deadline(600)))
        self.assertEqual(res.status, "partial"); self.assertIn("HTTP 400", res.final_message); self.assertNotIn("Playbook", res.final_message + res.summary)

    def test_cancel_inside_model_loop_propagates(self):
        res = self._failing(CancelledError("evaluator cancelled")).run(self.ctx(f"write {self.wd}/hello.txt"), self.env, Guard(Deadline(600)))
        self.assertEqual(res.status, "cancelled"); self.assertNotIn("Playbook", res.final_message + res.summary)

    def test_default_agent_behaviour_unchanged_for_local_use(self):
        from engineering_agent.agent.agent import EngineeringAgent
        from engineering_agent.agent.tools import Session
        class Boom:
            available, tokens_in, tokens_out = True, 0, 0
            def chat(s, *a, **k): raise RuntimeError("endpoint down")
        ag = EngineeringAgent(Session(out_dir=self.root / "o"), Boom()); out = ag.run("size LV cables for 32 feeders voltage drop", [])
        self.assertEqual(out["mode"], "offline"); self.assertIn("Playbook", out["answer"])                         # original local fallback still works


class CompareScriptTests(unittest.TestCase):
    def test_compare_reports_structural_results_only(self):
        sys.path.insert(0, str(ROOT / "scripts")); import compare_models
        with tempfile.TemporaryDirectory() as d:
            t = Path(d) / "tasks" / "t1"; t.mkdir(parents=True); (t / "model.json").write_text(json.dumps(model_to_dict(demo_model())))
            (t / "task.md").write_text("Check the plant room model for clashes."); (t / "outputs.json").write_text(json.dumps(["r.md"]))
            os.environ["MODEL_BASE_URL"] = "http://should-be-cleared.invalid/v1"
            try:
                rows = compare_models.compare(Path(d) / "tasks", {"offline": {}}, llm_factory=lambda g, u: ScriptedLLM([]))
                self.assertEqual(os.environ.get("MODEL_BASE_URL"), "http://should-be-cleared.invalid/v1")
            finally:
                os.environ.pop("MODEL_BASE_URL", None)
        r = rows["offline"]; self.assertEqual((r["tasks"], r["completed"], r["zero_valid_deliverables"]), (1, 1, 0)); self.assertIn("not an engineering score", r["note"])


if __name__ == "__main__":
    unittest.main()
