from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from neu.engine.budget import PRIO_WATCH

log = logging.getLogger("neu.watch")

TARGET_INTERVAL = 1.0
CLOSED_REFRESH = 30.0


class WatchLoop:
    def __init__(self, rt, *, target_interval: float = TARGET_INTERVAL, closed_refresh: float = CLOSED_REFRESH):
        self.rt = rt
        self.target_interval = target_interval
        self.closed_refresh = closed_refresh
        self.actual_interval: float | None = None
        self.watched = 0
        self.rounds = 0
        self.last_read: dict[tuple[str, str], float] = {}
        self._next_due: dict[tuple[str, str], float] = {}
        self._last_start: dict[tuple[str, str], float] = {}
        self._gaps: dict[tuple[str, str], float] = {}
        self._inflight: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        self._pending: dict[str, dict] = {}
        self._last_flush = time.monotonic()
        self._was_open = False
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="watch")
        self._thread = threading.Thread(target=self._run, name="watch-loop", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._thread.join()
        self._pool.shutdown(wait=True, cancel_futures=True)

    def wake(self) -> None:
        with self._lock:
            self._next_due.clear()
        self._wake.set()

    def reset_context(self) -> None:
        with self._lock:
            for cache in (self._pending, self.last_read, self._next_due, self._gaps, self._last_start):
                cache.clear()
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            delay = 0.5
            try:
                delay = self._tick()
            except Exception:
                log.exception("vòng canh lỗi")
            self._wake.wait(max(0.01, delay))
            self._wake.clear()

    def _tick(self) -> float:
        rt = self.rt
        targets = rt.watch_targets()
        self.watched = len(targets)
        if not rt.can_poll():
            self.actual_interval = None
            self._was_open = False
            return 0.5
        gate_open = rt.watch_hot()
        if gate_open != self._was_open:
            self._was_open = gate_open
            with self._lock:
                self._next_due.clear()
                self._gaps.clear()
        interval = self.target_interval if gate_open else self.closed_refresh
        now = time.monotonic()
        wait = 0.25
        with self._lock:
            for t in targets:
                if t in self._inflight:
                    continue
                due = self._next_due.get(t, 0.0)
                if now >= due:
                    self._inflight.add(t)
                    self._next_due[t] = now + interval
                    self._pool.submit(self._fetch, t, gate_open)
                else:
                    wait = min(wait, due - now)
            known = set(targets)
            for d in (self._next_due, self._gaps, self._last_start):
                for t in [k for k in d if k not in known]:
                    d.pop(t, None)
            self.actual_interval = (round(sum(self._gaps.values()) / len(self._gaps), 3)
                                    if gate_open and self._gaps else None)
        if now - self._last_flush >= self.target_interval:
            self._flush(now)
        return max(0.01, min(wait, self.target_interval - (now - self._last_flush)))

    def _flush(self, now: float) -> None:
        with self.rt.lock:
            with self._lock:
                batch, self._pending = list(self._pending.values()), {}
                self._last_flush = now
            self.rounds += 1
            self.rt.publish_seat_batch(batch)

    def _fetch(self, target, gate_open: bool) -> None:
        course_id, rtype = target
        rt = self.rt
        started = time.monotonic()
        try:
            context = rt.read_context()
            session, program = context[:2]
            if session is None or not program:
                return
            ts = time.time()
            rows, err = rt.fetch_course_classes(session, program, rtype, course_id, priority=PRIO_WATCH)
            with rt.lock:
                if context != rt.read_context() or self._stop.is_set():
                    return
                if rows is not None:
                    self.last_read[target] = time.time()
                    rows_view = rt.apply_seat_round([(rows, err)], [target], ts=ts, publish=False)
                    with self._lock:
                        for row in rows_view:
                            self._pending[row["class_id"]] = row
                with self._lock:
                    prev = self._last_start.get(target)
                    if gate_open and prev is not None:
                        self._gaps[target] = started - prev
                    self._last_start[target] = started
        except Exception:
            log.exception("đọc lớp %s lỗi", course_id)
        finally:
            with self._lock:
                self._inflight.discard(target)
            self._wake.set()
