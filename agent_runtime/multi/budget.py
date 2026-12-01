"""Mission budget shared by every agent in one review turn.

``llm_guard`` is not usable here: ``run_rule_check`` and ``self_review`` call
``llm_guard.begin()`` which resets its thread-local counters mid-mission. This
budget is independent, thread-safe and shared by the supervisor and all
specialists.
"""
import threading
import time


class MissionBudget:
    def __init__(self, timeout_s: float, max_calls: int):
        self.deadline = time.monotonic() + max(1.0, float(timeout_s))
        self.max_calls = max(1, int(max_calls))
        self.used = 0
        self._lock = threading.Lock()

    def expired(self) -> bool:
        return time.monotonic() >= self.deadline

    def remaining_calls(self) -> int:
        with self._lock:
            return max(0, self.max_calls - self.used)

    def try_consume(self) -> bool:
        with self._lock:
            if self.used >= self.max_calls or time.monotonic() >= self.deadline:
                return False
            self.used += 1
            return True
