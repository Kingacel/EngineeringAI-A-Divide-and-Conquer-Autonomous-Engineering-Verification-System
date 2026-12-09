"""Deadline and cancellation management (competition: 6 h per task, timed-out tasks score 0).

HOW IT WORKS
    `Deadline` tracks the time left for a task and keeps a RESERVE for the final steps (writing, validating and
    transferring deliverables). `can_start(estimate_s)` answers "is it safe to begin an operation that needs about
    this long?" - callers must not start work that cannot finish before `usable_remaining()` reaches zero.
    `CancelToken` is a thread-safe flag set when the evaluator cancels (or the connection drops); every loop and
    every blocking wait checks it so no new operation is launched after cancellation. The clock is injectable
    so tests never sleep.
"""
from __future__ import annotations

import threading
import time


class CancelledError(Exception):
    pass


class DeadlineExceeded(Exception):
    pass


class CancelToken:
    def __init__(self):
        self._ev, self.reason = threading.Event(), ""

    def cancel(self, reason="cancelled"):
        self.reason = self.reason or reason
        self._ev.set()

    @property
    def cancelled(self) -> bool: return self._ev.is_set()

    def raise_if_cancelled(self):
        if self._ev.is_set():
            raise CancelledError(self.reason)

    def wait(self, seconds) -> bool:
        """Sleep up to `seconds`; returns True if cancelled meanwhile."""
        return self._ev.wait(seconds)


class Deadline:
    def __init__(self, total_s: float, reserve_s: float | None = None, clock=time.monotonic):
        self.clock, self.total_s, self.start = clock, float(total_s), clock()
        # reserve for the final steps (verify + write deliverables): 8 % of the budget, between 20 s and 240 s (the official sample
        # wraps up 240 s before the limit), and never more than a third of it
        self.reserve_s = min(total_s / 3, max(20.0, min(240.0, total_s * 0.08))) if reserve_s is None else float(reserve_s)

    def elapsed(self) -> float: return self.clock() - self.start
    def remaining(self) -> float: return max(0.0, self.total_s - self.elapsed())
    def usable_remaining(self) -> float: return max(0.0, self.remaining() - self.reserve_s)
    def expired(self) -> bool: return self.remaining() <= 0.0
    def in_reserve(self) -> bool: return self.usable_remaining() <= 0.0

    def can_start(self, estimate_s: float = 0.0) -> bool:
        """True only if an operation estimated at `estimate_s` finishes before the reserve window begins."""
        return self.usable_remaining() > max(estimate_s, 0.0)

    def timeout_for(self, wanted_s: float, final_stage=False) -> float:
        """Clamp a requested timeout to what is left (final stage may use the reserve)."""
        left = self.remaining() if final_stage else self.usable_remaining()
        return max(0.1, min(wanted_s, left))

    def check(self, final_stage=False):
        if (self.expired() if final_stage else self.in_reserve()):
            raise DeadlineExceeded(f"{self.remaining():.1f}s left (reserve {self.reserve_s:.0f}s)")


class Guard:
    """Bundles deadline + cancellation so one object is threaded through the adapter."""

    def __init__(self, deadline: Deadline, cancel: CancelToken | None = None):
        self.deadline, self.cancel = deadline, cancel or CancelToken()

    def should_stop(self) -> bool:
        return self.cancel.cancelled or self.deadline.in_reserve()

    def check(self, final_stage=False):
        self.cancel.raise_if_cancelled(); self.deadline.check(final_stage)
