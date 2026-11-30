from __future__ import annotations

import json
import logging
import queue
import threading
import time
import urllib.request
import urllib.error

from neu.notify.errors import RateLimited, retry_after_of

log = logging.getLogger("neu.discord")

MAX_LEN = 1900
MAX_QUEUE = 100
_STOP = object()


def deliver(webhook_url: str, content: str, username: str = "DKTC_NEU") -> bool:
    if not webhook_url or "XXXX" in webhook_url:
        log.warning("discord webhook not configured — message dropped")
        return False

    chunks = []
    remaining = content
    while remaining:
        chunks.append(remaining[:MAX_LEN])
        remaining = remaining[MAX_LEN:]
    chunks = chunks[:4]

    ok = True
    for chunk in chunks:
        body = json.dumps({"content": chunk, "username": username}).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=body,
            headers={"Content-Type": "application/json",
                     "User-Agent": "DKTC_NEU/2.0 (+https://devin.ai)"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status not in (200, 204):
                    log.error("discord webhook returned HTTP %s", resp.status)
                    ok = False
        except urllib.error.HTTPError as e:
            body_bytes = e.read()
            if e.code == 429:
                raise RateLimited(retry_after_of(e.headers, body_bytes)) from e
            log.error("discord webhook HTTP %s: %s", e.code, body_bytes[:200])
            ok = False
        except Exception as e:
            log.error("discord webhook failed: %s", e)
            ok = False
        time.sleep(0.5)
    return ok


class DiscordSender:

    def __init__(self, webhook_url: str, *, username: str = "DKTC_NEU", transport=None):
        self.webhook_url = webhook_url
        self.username = username
        self.transport = transport or deliver
        self.queue: queue.Queue = queue.Queue(maxsize=MAX_QUEUE)
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._stats = {
            "enqueued": 0,
            "sent": 0,
            "failed": 0,
            "dropped": 0,
        }
        self._invalid_logged = False

    def _valid(self) -> bool:
        return bool(self.webhook_url) and "XXXX" not in self.webhook_url

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name="discord-webhook-worker",
            )
            self._worker.start()

    def send(self, content: str, username: str | None = None) -> bool:
        if not self._valid():
            with self._lock:
                self._stats["dropped"] += 1
                if not self._invalid_logged:
                    self._invalid_logged = True
                    log.warning("discord webhook not configured — notifications will be dropped")
            return False
        self._ensure_worker()
        try:
            self.queue.put_nowait((str(content), username or self.username))
        except queue.Full:
            with self._lock:
                self._stats["dropped"] += 1
            log.error("discord notification queue full — dropping alert instead of blocking monitor")
            return False
        with self._lock:
            self._stats["enqueued"] += 1
        return True

    def _worker_loop(self) -> None:
        while True:
            item = self.queue.get()
            try:
                if item is _STOP:
                    return
                content, username = item
                try:
                    ok = bool(self.transport(self.webhook_url, content, username))
                except Exception as e:
                    log.error("discord worker transport crashed: %s", e)
                    ok = False
                with self._lock:
                    if ok:
                        self._stats["sent"] += 1
                    else:
                        self._stats["failed"] += 1
            finally:
                try:
                    self.queue.task_done()
                except ValueError:
                    pass

    def close(self) -> None:
        try:
            self.queue.put_nowait(_STOP)
        except queue.Full:
            pass

    def stats(self) -> dict:
        with self._lock:
            out = dict(self._stats)
        out.update({
            "queued": self.queue.qsize(),
            "worker_alive": bool(self._worker and self._worker.is_alive()),
            "configured": self._valid(),
        })
        return out


_senders: dict[str, DiscordSender] = {}
_senders_lock = threading.Lock()


def sender_for(webhook_url: str) -> DiscordSender:
    key = str(webhook_url or "")
    with _senders_lock:
        sender = _senders.get(key)
        if sender is None:
            sender = DiscordSender(key)
            _senders[key] = sender
        return sender


def send(webhook_url: str, content: str, username: str = "DKTC_NEU") -> bool:
    return sender_for(webhook_url).send(content, username=username)


def stats() -> dict:
    with _senders_lock:
        senders = list(_senders.values())
    rows = [s.stats() for s in senders]
    return {
        "enqueued": sum(int(s.get("enqueued", 0)) for s in rows),
        "sent": sum(int(s.get("sent", 0)) for s in rows),
        "failed": sum(int(s.get("failed", 0)) for s in rows),
        "dropped": sum(int(s.get("dropped", 0)) for s in rows),
        "queued": sum(int(s.get("queued", 0)) for s in rows),
        "workers": sum(1 for s in rows if s.get("worker_alive")),
    }
