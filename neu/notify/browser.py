from __future__ import annotations

import queue
import threading
import time
from collections import deque


class EventBus:
    def __init__(self, capacity: int = 500, subscriber_queue: int = 1000):
        self.epoch = str(int(time.time() * 1000))
        self._seq = 0
        self._buffer: deque = deque(maxlen=capacity)
        self._subs: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self._sub_queue = subscriber_queue
        self._closed = False

    def publish(self, event: str, data) -> str:
        with self._lock:
            self._seq += 1
            ev = (f"{self.epoch}:{self._seq}", event, data)
            self._buffer.append(ev)
            for q in tuple(self._subs):
                try:
                    q.put_nowait(ev)
                except queue.Full:
                    self._subs.discard(q)
                    q.overflow = True  # type: ignore[attr-defined]
            return ev[0]

    def current_id(self) -> str:
        with self._lock:
            return f"{self.epoch}:{self._seq}"

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for q in self._subs:
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
            self._subs.clear()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=self._sub_queue)
        with self._lock:
            if self._closed:
                q.put_nowait(None)
            else:
                self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def since(self, last_id: str | None) -> list | None:
        if not last_id:
            return []
        epoch, _, seq = str(last_id).partition(":")
        with self._lock:
            if epoch != self.epoch or len(seq) > 20 or not seq.isascii() or not seq.isdigit():
                return None
            n = int(seq)
            if n >= self._seq:
                return []
            if not self._buffer or int(self._buffer[0][0].split(":")[1]) > n + 1:
                return None
            return [ev for ev in self._buffer if int(ev[0].split(":")[1]) > n]
