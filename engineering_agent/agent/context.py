"""Context-growth control for the LLM loop.

HOW IT WORKS
    `trim_messages(msgs, max_chars, keep_last)` keeps the system prompt, the first user message and the most recent
    `keep_last` messages verbatim, and shortens the CONTENT of older tool results (never removes messages, so every
    assistant tool_call keeps its matching tool result - providers reject orphaned calls). It is a no-op under budget.
"""
from __future__ import annotations


def _size(m) -> int:
    return len(str(m.get("content") or "")) + sum(len(str(c.get("function", {}).get("arguments", ""))) for c in (m.get("tool_calls") or []))


def trim_messages(msgs: list, max_chars: int = 120_000, keep_last: int = 8, stub_chars: int = 300) -> list:
    if sum(_size(m) for m in msgs) <= max_chars:
        return msgs
    out = [dict(m) for m in msgs]
    protected = set(range(min(2, len(out)))) | set(range(max(0, len(out) - keep_last), len(out)))
    for i, m in enumerate(out):
        if i in protected or m.get("role") != "tool":
            continue
        c = str(m.get("content") or "")
        if len(c) > stub_chars:
            m["content"] = c[:stub_chars] + f"... [older tool output shortened: {len(c)} chars]"
        if sum(_size(x) for x in out) <= max_chars:
            break
    return out
