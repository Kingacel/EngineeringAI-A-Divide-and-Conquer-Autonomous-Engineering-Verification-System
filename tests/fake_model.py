"""A fake OpenAI-compatible model endpoint for offline end-to-end tests.

HOW IT WORKS: serves POST /v1/chat/completions on localhost. It CHECKS every request the way the evaluator's gateway would
(exact MODEL_NAME, bearer key, `max_completion_tokens` present, NO `temperature`, tool messages paired with calls) and records
violations; replies come from a script `script(request_json, call_index) -> assistant message dict (or an int HTTP status to simulate failures)`.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeModel:
    def __init__(self, script, model="gemini-3.1-pro-preview", key="test-key-not-real"):
        self.script, self.model, self.key = script, model, key
        self.requests, self.violations, self.calls = [], [], 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body); n = outer.calls; outer.calls += 1
                if self.headers.get("Authorization") != f"Bearer {outer.key}":
                    outer.violations.append("bad or missing bearer key")
                if body.get("model") != outer.model:
                    outer.violations.append(f"model {body.get('model')!r} is not the injected {outer.model!r}")
                if "temperature" in body:
                    outer.violations.append("temperature must not be sent (Claude Opus 5.5 answers 400)")
                if "max_completion_tokens" not in body:
                    outer.violations.append("max_completion_tokens missing")
                calls = {c["id"] for m in body["messages"] for c in (m.get("tool_calls") or [])}
                for m in body["messages"]:
                    if m.get("role") == "tool" and m.get("tool_call_id") not in calls:
                        outer.violations.append("tool result without its call")
                out = outer.script(body, n)
                if isinstance(out, int):
                    data = json.dumps({"error": {"message": f"simulated {out}"}}).encode()
                    self.send_response(out); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); return
                data = json.dumps({"choices": [{"message": out, "finish_reason": "stop"}],
                                   "usage": {"prompt_tokens": 100 + n, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 40}}}).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

            def log_message(self, *a): pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def base(self): return f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
    def close(self): self.srv.shutdown()


def tool_call(name, args, cid="call_1", **extra):
    return {"role": "assistant", "content": None, "tool_calls": [{"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}, **extra}]}


def text(t): return {"role": "assistant", "content": t}
