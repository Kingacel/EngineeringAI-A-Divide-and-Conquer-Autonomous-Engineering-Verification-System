"""AI AGENT LAYER (2/4) - minimal model client.

HOW IT WORKS
    Talks to any OpenAI-compatible /chat/completions endpoint with function calling, using only
    urllib (no SDK dependency). Endpoint and key come from the environment (MODEL_BASE_URL or
    OPENAI_BASE_URL, MODEL_API_KEY or OPENAI_API_KEY, AGENT_MODEL) - nothing is stored in code.
    If no endpoint is configured `LLMClient.available` is False and the agent falls back to the
    deterministic router, so the system is usable (and testable) offline.
"""
from __future__ import annotations

import json
import os
import urllib.request


class LLMClient:
    def __init__(self, base_url=None, api_key=None, model=None, timeout=300):
        self.base = (base_url or os.environ.get("MODEL_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or "").rstrip("/")
        self.key = api_key or os.environ.get("MODEL_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
        self.model = model or os.environ.get("AGENT_MODEL", "default")
        self.anthropic_base = (os.environ.get("ANTHROPIC_BASE_URL") or "").rstrip("/")
        self.timeout, self.tokens_in, self.tokens_out, self.calls = timeout, 0, 0, 0

    @property
    def available(self): return bool(self.base or self.anthropic_base)

    def chat(self, messages, tools=None, temperature=0.0):
        if not self.base and self.anthropic_base:
            return self._chat_anthropic(messages, tools, temperature)
        body = {"model": self.model, "messages": messages, "temperature": temperature}
        if tools:
            body["tools"] = tools
        req = urllib.request.Request(self.base + "/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read())
        u = data.get("usage", {})
        self.calls += 1; self.tokens_in += u.get("prompt_tokens", 0); self.tokens_out += u.get("completion_tokens", 0)
        return data["choices"][0]["message"]

    # ---- Anthropic Messages API adapter (evaluator injects ANTHROPIC_BASE_URL for Claude models) ----
    def _chat_anthropic(self, messages, tools, temperature):
        system = "\n".join(m["content"] for m in messages if m["role"] == "system")
        conv = []
        for m in messages:
            if m["role"] == "user":
                conv.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                blocks = ([{"type": "text", "text": m["content"]}] if m.get("content") else [])
                for c in m.get("tool_calls") or []:
                    blocks.append({"type": "tool_use", "id": c["id"], "name": c["function"]["name"], "input": json.loads(c["function"].get("arguments") or "{}")})
                conv.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "..."}]})
            elif m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if conv and conv[-1]["role"] == "user" and isinstance(conv[-1]["content"], list):
                    conv[-1]["content"].append(block)
                else:
                    conv.append({"role": "user", "content": [block]})
        body = {"model": self.model, "max_tokens": 8000, "system": system, "messages": conv, "temperature": temperature}
        if tools:
            body["tools"] = [{"name": t["function"]["name"], "description": t["function"]["description"], "input_schema": t["function"]["parameters"]} for t in tools]
        req = urllib.request.Request(self.anthropic_base + "/v1/messages", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "x-api-key": os.environ.get("ANTHROPIC_API_KEY", self.key), "anthropic-version": "2023-06-01"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read())
        u = data.get("usage", {})
        self.calls += 1; self.tokens_in += u.get("input_tokens", 0); self.tokens_out += u.get("output_tokens", 0)
        text = "".join(b.get("text", "") for b in data["content"] if b["type"] == "text")
        calls = [{"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b["input"])}} for b in data["content"] if b["type"] == "tool_use"]
        return {"role": "assistant", "content": text or None, **({"tool_calls": calls} if calls else {})}
