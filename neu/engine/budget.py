from __future__ import annotations

import heapq
import itertools
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass

PRIO_WRITE = 0
PRIO_READBACK = 1
PRIO_QUOTA = 2
PRIO_WATCH = 3
PRIO_CATALOG = 4

HARD_CAP_MAX = 10.0


class BudgetBlocked(RuntimeError):

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass
class Ticket:
    priority: int
    granted_at: float
    dispatched: bool = False


class RequestBudget:
    def __init__(self, hard_cap: float = HARD_CAP_MAX, max_in_flight: int = 6, *,
                 window: float = 1.12, recover_after: float = 60.0, step_every: float = 10.0,
                 slow_p50_s: float = 1.0, circuit_after_403: int = 3, clock=time.monotonic):
        self._cond = threading.Condition(threading.Lock())
        self._clock = clock
        self.hard_cap = min(HARD_CAP_MAX, float(hard_cap))
        self.dynamic_cap = self.hard_cap
        self.max_in_flight = int(max_in_flight)
        self.window = float(window)
        self.recover_after = float(recover_after)
        self.step_every = float(step_every)
        self.slow_p50_s = float(slow_p50_s)
        self.circuit_after_403 = int(circuit_after_403)
        self.in_flight = 0
        self.max_seen_in_flight = 0
        self._sent: deque[float] = deque()
        self._preparing = 0
        self._recent_rate: deque[float] = deque()
        self._latencies: deque[float] = deque(maxlen=20)
        self._waiters: list[tuple[int, int]] = []
        self._seq = itertools.count()
        self._closed = False
        self.backoff_until = 0.0
        self.consecutive_403 = 0
        self.circuit_open = False
        self.last_decrease = -1e18
        self.last_change = -1e18
        self.last_error: str | None = None
        self.total_sent = 0
        self.burst = 3.0
        self._tokens = self.burst
        self._refill_at = clock()

    def effective_cap(self) -> float:
        return max(1.0, min(self.hard_cap, self.dynamic_cap))

    def acquire(self, priority: int, timeout: float | None = None) -> Ticket:
        deadline = None if timeout is None else self._clock() + timeout
        with self._cond:
            me = (int(priority), next(self._seq))
            heapq.heappush(self._waiters, me)
            try:
                while True:
                    if self._closed:
                        raise BudgetBlocked("closed", "Ứng dụng đang dừng.")
                    if self.circuit_open:
                        raise BudgetBlocked("circuit_open", "Ngắt mạch sau 3 lần HTTP 403 liên tiếp; chờ người dùng bấm thử lại.")
                    now = self._clock()
                    self._maybe_increase(now)
                    wait = self._wait_needed(me, now)
                    if wait <= 0:
                        heapq.heappop(self._waiters)
                        self.in_flight += 1
                        self.max_seen_in_flight = max(self.max_seen_in_flight, self.in_flight)
                        self._preparing += 1
                        self._tokens -= 1.0
                        self._cond.notify_all()
                        return Ticket(int(priority), now)
                    if deadline is not None:
                        remaining = deadline - now
                        if remaining <= 0:
                            raise BudgetBlocked("timeout", "Hết ngân sách request trong thời gian chờ.")
                        wait = min(wait, remaining)
                    self._cond.wait(min(wait, 0.25))
            except BaseException:
                if me in self._waiters:
                    self._waiters.remove(me)
                    heapq.heapify(self._waiters)
                    self._cond.notify_all()
                raise

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def _wait_needed(self, me, now: float) -> float:
        if self._waiters[0] != me:
            return 0.05
        if now < self.backoff_until:
            return self.backoff_until - now
        if self.in_flight >= self.max_in_flight:
            return 0.05
        while self._sent and now - self._sent[0] >= self.window:
            self._sent.popleft()
        cap = int(self.effective_cap())
        available = cap - self._preparing
        if available <= 0:
            return 0.05
        if len(self._sent) >= available:
            return self._sent[len(self._sent) - available] + self.window - now + 0.001
        rate = cap / self.window
        self._tokens = min(self.burst, cap, self._tokens + (now - self._refill_at) * rate)
        self._refill_at = now
        if self._tokens < 1.0:
            return (1.0 - self._tokens) / rate + 0.0005
        return 0.0

    def mark_dispatched(self, ticket: Ticket) -> None:
        with self._cond:
            now = self._clock()
            ticket.dispatched = True
            self._preparing -= 1
            self._sent.append(now)
            self._recent_rate.append(now)
            self.total_sent += 1

    def release(self, ticket: Ticket | None, *, status: int | None = None, latency_s: float | None = None,
                retry_after: float | None = None, soft_block: bool = False, error: str | None = None) -> None:
        with self._cond:
            if ticket is not None:
                self.in_flight = max(0, self.in_flight - 1)
                if not ticket.dispatched:
                    self._preparing -= 1
            now = self._clock()
            if latency_s is not None:
                self._latencies.append(float(latency_s))
            if status == 403:
                self.consecutive_403 += 1
                self.last_error = "HTTP 403 từ portal"
                if self.consecutive_403 >= self.circuit_after_403:
                    self.circuit_open = True
            elif status is not None:
                self.consecutive_403 = 0
            if status == 429:
                self.last_error = "HTTP 429 từ portal"
                self._decrease(now)
                self.backoff_until = max(self.backoff_until, now + (retry_after if retry_after is not None else 1.0))
            elif soft_block:
                self.last_error = error or "Portal trả 200 nhưng không phải JSON hợp lệ"
                self._decrease(now)
            elif retry_after is not None:
                self.backoff_until = max(self.backoff_until, now + retry_after)
            elif error:
                self.last_error = error
            if len(self._latencies) >= 10 and statistics.median(self._latencies) > self.slow_p50_s:
                self.last_error = f"Portal chậm: p50 {statistics.median(self._latencies) * 1000:.0f} ms"
                self._decrease(now)
            self._cond.notify_all()

    def _decrease(self, now: float) -> None:
        self.dynamic_cap = max(1.0, self.effective_cap() / 2.0)
        self.last_decrease = now
        self.last_change = now
        self._latencies.clear()

    def _maybe_increase(self, now: float) -> None:
        if (self.dynamic_cap < self.hard_cap and now - self.last_decrease >= self.recover_after
                and now - self.last_change >= self.step_every):
            self.dynamic_cap = min(self.hard_cap, self.dynamic_cap + 1.0)
            self.last_change = now

    def reset_circuit(self) -> None:
        with self._cond:
            self.circuit_open = False
            self.consecutive_403 = 0
            self.last_error = None
            self._cond.notify_all()

    def set_hard_cap(self, value: float) -> None:
        with self._cond:
            self.hard_cap = max(1.0, min(HARD_CAP_MAX, float(value)))
            self.dynamic_cap = min(self.dynamic_cap, self.hard_cap)
            self._cond.notify_all()

    def throttled(self) -> bool:
        with self._cond:
            return self.dynamic_cap < self.hard_cap or self._clock() < self.backoff_until

    def snapshot(self) -> dict:
        with self._cond:
            now = self._clock()
            self._maybe_increase(now)
            while self._recent_rate and now - self._recent_rate[0] > 5.0:
                self._recent_rate.popleft()
            backoff = self.backoff_until - now
            return {
                "req_per_sec": round(len(self._recent_rate) / 5.0, 2),
                "dynamic_cap_rps": round(self.effective_cap(), 2),
                "hard_cap_rps": self.hard_cap,
                "in_flight": self.in_flight,
                "max_in_flight": self.max_in_flight,
                "p50_ms": round(statistics.median(self._latencies) * 1000) if self._latencies else None,
                "backoff_until": (time.time() + backoff) if backoff > 0 else None,
                "consecutive_403": self.consecutive_403,
                "circuit_open": self.circuit_open,
                "last_error": self.last_error,
            }
