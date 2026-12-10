"""Model access for the PLE evaluator: the injected model, bounded retries, deadline-aware timeouts, per-call usage reports.

HOW IT WORKS
    * `model_config()` reads what the evaluator injects (docs/models.md): MODEL_NAME (the exact model id), MODEL_BASE_URL / OPENAI_BASE_URL
      (OpenAI Chat Completions endpoint) and MODEL_API_KEY / OPENAI_API_KEY. If any is missing it raises `ModelConfigError` naming the
      variable - there is NO fallback to a default model name. Keys are read only from the environment, never stored or logged.
    * `ResilientLLM.chat` sends one OpenAI-style request per call with `model` = the injected MODEL_NAME, `max_completion_tokens`
      (MAX_OUTPUT_TOKENS, default 32000) and NO temperature (Claude Opus 5.5 returns 400 for it). Claude gets cache_control marks on the system
      prompt and the newest message. `reasoning_effort` is sent only when REASONING_EFFORT is set (the gateway defaults to the model's highest).
      The assistant message is returned exactly as the endpoint produced it (minus null fields) so provider fields such as Gemini's thought
      signatures survive the next turn.
    * Retries: 408/409/425/429/5xx, dropped connections, timeouts and malformed (choice-less) replies are retried with exponential backoff +
      jitter, honouring Retry-After, at most `max_attempts`; 400/401/403/404/413/422 are NOT retried (an invalid request counts against the
      score) - except a 400 that says the context is full, which shortens old tool results once and retries. Each attempt's timeout is clamped
      to the task deadline and no sleep may run into the wrap-up reserve.
    * Usage: after every SUCCESSFUL response `on_usage(model, input_tokens, output_tokens, cached_tokens)` is called exactly once
      (the handler forwards it to `session.usage`).
    * Network: only the injected endpoint is contacted. (The evaluator's egress proxy is honoured automatically through the standard
      HTTPS_PROXY environment variables by urllib.)
"""
from __future__ import annotations

import functools
import http.client
import json
import os
import random
import re
import socket
import threading
import time
import urllib.error
import urllib.request

from engineering_agent.agent.context import trim_messages

from .deadline import CancelledError, Guard

RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
NO_RETRY_STATUS = {400, 401, 403, 404, 413, 422}
CONTEXT_FULL = re.compile(r"context.?(length|window)|prompt is too long|maximum prompt length|exceed[^.]{0,40}(token|context)", re.I)
DEFAULT_MAX_OUTPUT = 32000
CUT_KEEP = 1000


class _Holder:
    """Remembers the socket of ONE in-flight model request so another thread can close it (cancel must stop model calls immediately)."""
    sock = None
    aborted = False

    def abort(self):
        self.aborted = True
        sock = self.sock
        if sock is not None:
            for fn in (lambda: sock.shutdown(socket.SHUT_RDWR), sock.close):
                try:
                    fn()
                except OSError:
                    pass


def _capturing(base_cls, holder):
    class Conn(base_cls):
        def connect(self):
            super().connect()                      # includes the proxy CONNECT tunnel and TLS
            holder.sock = self.sock
    return Conn


class _HTTP(urllib.request.HTTPHandler):
    def __init__(self, holder): super().__init__(); self.holder = holder
    def http_open(self, req): return self.do_open(_capturing(http.client.HTTPConnection, self.holder), req)


class _HTTPS(urllib.request.HTTPSHandler):
    def __init__(self, holder): super().__init__(); self.holder = holder
    def https_open(self, req): return self.do_open(_capturing(http.client.HTTPSConnection, self.holder), req, context=self._context)


def _post(req, timeout, holder):
    """Open `req` with the standard opener (so HTTPS_PROXY / HTTP_PROXY are honoured) but through connections the holder can close."""
    return urllib.request.build_opener(_HTTP(holder), _HTTPS(holder)).open(req, timeout=timeout)


class ModelError(Exception):
    def __init__(self, msg, status=None, retryable=False):
        super().__init__(msg)
        self.status, self.retryable = status, retryable


class ModelConfigError(ModelError):
    pass


def model_config(env=None) -> dict:
    """The injected model: {"name","base","key"}. Raises ModelConfigError naming every missing variable (no silent default)."""
    e = os.environ if env is None else env
    name = (e.get("MODEL_NAME") or "").strip()
    base = (e.get("MODEL_BASE_URL") or e.get("OPENAI_BASE_URL") or "").strip().rstrip("/")
    key = (e.get("MODEL_API_KEY") or e.get("OPENAI_API_KEY") or "").strip()
    missing = [n for n, v in (("MODEL_NAME", name), ("MODEL_BASE_URL (or OPENAI_BASE_URL)", base), ("MODEL_API_KEY (or OPENAI_API_KEY)", key)) if not v]
    if missing:
        raise ModelConfigError("the evaluator did not inject the model settings: missing " + ", ".join(missing) +
                               ". The harness never substitutes a default model; check that submission.yaml model_api is a google-cloud/<id> model.")
    return {"name": name, "base": base, "key": key}


def configured(env=None) -> bool:
    e = os.environ if env is None else env
    return any(e.get(v) for v in ("MODEL_NAME", "MODEL_BASE_URL", "OPENAI_BASE_URL"))


def marked(messages, model: str):
    """Claude only caches prefixes at explicit breakpoints: mark the system prompt and the newest message (docs/models.md)."""
    if "claude" not in model.lower() or not messages:
        return messages
    out = list(messages)
    for i in {0, len(out) - 1}:
        m, c = out[i], out[i].get("content")
        if isinstance(c, str) and c:
            out[i] = {**m, "content": [{"type": "text", "text": c, "cache_control": {"type": "ephemeral"}}]}
        else:
            out[i] = {**m, "cache_control": {"type": "ephemeral"}}
    return out


def clean_message(m: dict) -> dict:
    """The endpoint's assistant message without null fields (provider extras such as thought signatures are kept)."""
    out = {k: v for k, v in m.items() if v is not None}
    if out.get("tool_calls"):
        out["tool_calls"] = [{k: v for k, v in c.items() if v is not None} for c in out["tool_calls"]]
    return out


def shorten_tool_results(messages) -> bool:
    """Context is full: cut the older half of long tool results (like the official sample). Returns whether anything changed."""
    long = [i for i, m in enumerate(messages) if m.get("role") == "tool" and len(str(m.get("content") or "")) > 2 * CUT_KEEP]
    if not long:
        return False
    for i in long[: max(1, len(long) // 2)]:
        messages[i] = {**messages[i], "content": str(messages[i]["content"])[:CUT_KEEP] + "\n[... cut to save context; run the tool again if needed]"}
    return True


class ResilientLLM:
    def __init__(self, guard: Guard | None = None, on_usage=None, env=None, model: str | None = None, max_attempts=5, base_delay=2.0, max_delay=60.0,
                 request_timeout=1800.0, max_context_chars=120_000, sleep=time.sleep, rng=None):
        cfg = model_config(env)
        self.model = model or cfg["name"]
        self.base, self._key = cfg["base"], cfg["key"]
        self.guard, self.on_usage, self.max_attempts, self.base_delay, self.max_delay = guard, on_usage, max_attempts, base_delay, max_delay
        self.request_timeout, self.max_context_chars, self._sleep, self._rng = request_timeout, max_context_chars, sleep, rng or random.Random()
        e = os.environ if env is None else env
        self.max_output = int(e.get("MAX_OUTPUT_TOKENS") or DEFAULT_MAX_OUTPUT)
        self.effort = (e.get("REASONING_EFFORT") or "").strip() or None
        self.calls = self.retries = self.failures = self.tokens_in = self.tokens_out = self.tokens_cached = 0
        self.available = True

    # kept for the agent / logs: never contains the key
    def usage(self) -> dict:
        return {"model": self.model, "calls": self.calls, "retries": self.retries, "failures": self.failures,
                "prompt_tokens": self.tokens_in, "completion_tokens": self.tokens_out, "cached_tokens": self.tokens_cached}

    def _delay(self, attempt, retry_after=None):
        if retry_after is not None:
            return min(self.max_delay, float(retry_after))
        return min(self.max_delay, self.base_delay * (2 ** attempt)) * (0.5 + self._rng.random() / 2)

    def _request(self, messages, tools, timeout):
        body = {"model": self.model, "messages": marked(messages, self.model), "max_completion_tokens": self.max_output}
        if tools:
            body["tools"] = tools
        if self.effort:
            body["reasoning_effort"] = self.effort
        req = urllib.request.Request(self.base + "/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": f"Bearer {self._key}"})
        holder, box = _Holder(), {}

        def work():
            try:
                with _post(req, timeout, holder) as r:
                    box["data"] = json.loads(r.read())
            except BaseException as e:             # re-raised in the calling thread
                box["err"] = e
        t = threading.Thread(target=work, daemon=True)
        t.start()
        while t.is_alive():
            t.join(0.2)
            if self.guard and self.guard.cancel.cancelled:       # evaluator cancelled: close the connection NOW, do not wait for the answer
                holder.abort()
                raise CancelledError(self.guard.cancel.reason)
        if "err" in box:
            raise box["err"]
        return box["data"]

    def chat(self, messages, tools=None, temperature=None):          # `temperature` accepted for interface compatibility, never sent
        messages = trim_messages(messages, self.max_context_chars)
        last, shortened = None, False
        for attempt in range(self.max_attempts):
            if self.guard:
                self.guard.cancel.raise_if_cancelled()
                if self.guard.deadline.in_reserve():
                    raise ModelError("deadline reached before the model call could start")
                timeout = self.guard.deadline.timeout_for(self.request_timeout)
            else:
                timeout = self.request_timeout
            wait = None
            try:
                data = self._request(messages, tools, timeout)
                choice = (data.get("choices") or [None])[0]
                if not choice or not isinstance(choice.get("message"), dict):
                    raise ModelError("malformed reply: no choice/message", None, True)      # treated like a dropped stream: retry
                u = data.get("usage") or {}
                cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
                self.calls += 1
                self.tokens_in += u.get("prompt_tokens", 0) or 0; self.tokens_out += u.get("completion_tokens", 0) or 0; self.tokens_cached += cached
                if self.on_usage and u:
                    self.on_usage(self.model, u.get("prompt_tokens", 0) or 0, u.get("completion_tokens", 0) or 0, cached)     # exactly once per successful call
                return clean_message(choice["message"])
            except urllib.error.HTTPError as e:
                status, ra = e.code, (e.headers.get("Retry-After") if e.headers else None)
                try:
                    detail = e.read()[:400].decode("utf-8", "replace")
                except Exception:
                    detail = ""
                last = ModelError(f"HTTP {status}: {detail}", status, status in RETRY_STATUS)
                if status == 400 and CONTEXT_FULL.search(detail) and not shortened:
                    shortened = True
                    messages = list(messages)
                    if shorten_tool_results(messages):
                        continue                                              # retry at once with a shorter conversation
                if status in NO_RETRY_STATUS or status not in RETRY_STATUS:
                    self.failures += 1
                    raise last
                wait = self._delay(attempt, ra if ra and str(ra).replace(".", "", 1).isdigit() else None)
            except ModelError as e:
                last = e
                wait = self._delay(attempt)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, json.JSONDecodeError) as e:
                last = ModelError(f"{type(e).__name__}: {e}", None, True)
                wait = self._delay(attempt)
            if attempt == self.max_attempts - 1:
                break
            if self.guard and self.guard.deadline.usable_remaining() <= wait:
                break                                                         # sleeping would eat the wrap-up reserve
            self.retries += 1
            if self.guard:
                if self.guard.cancel.wait(wait):
                    raise CancelledError(self.guard.cancel.reason)
            else:
                self._sleep(wait)
        self.failures += 1
        raise last or ModelError("model call failed")
