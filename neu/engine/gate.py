from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("neu.gate")

QUOTA_INTERVAL = 1.0
REGISTERED_INTERVAL = 30.0


class GateLoop:
    def __init__(self, rt, *, quota_interval: float = QUOTA_INTERVAL, registered_interval: float = REGISTERED_INTERVAL):
        self.rt = rt
        self.quota_interval = quota_interval
        self.registered_interval = registered_interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="gate-loop", daemon=True)
        self._last_sync = 0.0

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(5)

    def request_sync(self) -> None:
        self._last_sync = 0.0

    def _run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self._tick()
            except Exception:
                log.exception("vòng cổng lỗi")
            self._stop.wait(max(0.05, self.quota_interval - (time.monotonic() - started)))

    def _tick(self) -> None:
        rt = self.rt
        rt._check_circuit()
        if not rt.can_poll():
            return
        state = rt.poll_quota()
        if state["status"] != "open":
            return
        if time.monotonic() - self._last_sync >= self.registered_interval:
            self._last_sync = time.monotonic()
            rt.registered_sync.read_now()
        rt.reconcile_tick()
