from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections import deque

from neu import discord as discord_mod
from neu.notify.errors import DeliveryRejected, RateLimited, open_notification, permanent_http_error, retry_after_of

log = logging.getLogger("neu.notify")

MAX_QUEUE = 100
COALESCE_KINDS = frozenset({"seat_open"})
MAX_COALESCED_CHARS = 1800
RETRY_BASE = 1.0
RETRY_CAP = 60.0
CRITICAL_ATTEMPTS = 50
RATE_LIMIT_ATTEMPTS = 3


def telegram_transport(token: str, chat_id: str, text: str) -> bool:
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps({"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with open_notification(req, timeout=15) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as e:
        with e:
            if e.code == 429:
                raise RateLimited(retry_after_of(e.headers, e.read(8192))) from None
            if permanent_http_error(e.code):
                raise DeliveryRejected(f"Telegram HTTP {e.code}") from None
        return False
    except Exception as e:
        log.warning("Telegram gửi lỗi: %s", type(e).__name__)
        return False


def discord_transport(webhook: str, text: str) -> bool:
    return discord_mod.deliver(webhook, text)


class _Entry:
    __slots__ = ("kind", "text", "critical", "attempts", "ready_at")

    def __init__(self, kind: str | None, text: str, critical: bool):
        self.kind = kind
        self.text = text
        self.critical = critical
        self.attempts = 0
        self.ready_at = 0.0


class _Channel:
    def __init__(self, name: str, send, max_queue: int, *, retry_base: float = RETRY_BASE,
                 retry_cap: float = RETRY_CAP, critical_attempts: int = CRITICAL_ATTEMPTS):
        self.name = name
        self._send = send
        self._normal: deque[_Entry] = deque()
        self._critical: deque[_Entry] = deque()
        self._max = max_queue
        self._retry_base = retry_base
        self._retry_cap = retry_cap
        self._critical_attempts = critical_attempts
        self._cv = threading.Condition()
        self.stats = {"enqueued": 0, "sent": 0, "failed": 0, "dropped": 0, "coalesced": 0, "retried": 0}
        self._stop = False
        self._thread = threading.Thread(target=self._run, name=f"notify-{name}", daemon=True)
        self._thread.start()

    def put(self, text: str, critical: bool, kind: str | None = None) -> None:
        with self._cv:
            self.stats["enqueued"] += 1
            if critical:
                self._critical.append(_Entry(kind, text, True))
            else:
                last = self._normal[-1] if self._normal else None
                if (kind in COALESCE_KINDS and last is not None and not last.attempts and last.kind == kind
                        and len(last.text) + len(text) + 1 <= MAX_COALESCED_CHARS):
                    last.text += "\n" + text
                    self.stats["coalesced"] += 1
                    self._cv.notify()
                    return
                if len(self._normal) >= self._max:
                    self._normal.popleft()
                    self.stats["dropped"] += 1
                self._normal.append(_Entry(kind, text, False))
            self._cv.notify()

    def pending(self) -> int:
        with self._cv:
            return len(self._normal) + len(self._critical)

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._stop:
                    now = time.monotonic()
                    queues = [q for q in (self._critical, self._normal) if q]
                    ready = next((q for q in queues if q[0].ready_at <= now), None)
                    if ready is not None:
                        entry = ready.popleft()
                        break
                    self._cv.wait(min(q[0].ready_at for q in queues) - now if queues else None)
                if self._stop:
                    return
            delay = self._deliver(entry)
            if delay is not None:
                entry.ready_at = time.monotonic() + delay
                with self._cv:
                    (self._critical if entry.critical else self._normal).appendleft(entry)

    def _deliver(self, entry: _Entry) -> float | None:
        retry_after = None
        try:
            result = self._send(entry.text)
        except RateLimited as e:
            result, retry_after = False, e.seconds
            if e.remaining is not None:
                entry.text = e.remaining
        except DeliveryRejected:
            with self._cv:
                self.stats["failed"] += 1
            return None
        except Exception as e:
            log.warning("gửi %s lỗi: %s", self.name, type(e).__name__)
            result = False
        with self._cv:
            if result is None:
                self.stats["dropped"] += 1
                return None
            if result:
                self.stats["sent"] += 1
                return None
            entry.attempts += 1
            limit = self._critical_attempts if entry.critical else (RATE_LIMIT_ATTEMPTS if retry_after is not None else 1)
            if entry.attempts >= limit:
                self.stats["failed"] += 1
                return None
            self.stats["retried"] += 1
        backoff = min(self._retry_cap, self._retry_base * 2 ** (entry.attempts - 1))
        return max(0.01, retry_after if retry_after is not None else backoff)


class Notifier:
    def __init__(self, *, setting, secrets, telegram=None, discord=None, max_queue: int = MAX_QUEUE,
                 retry_base: float = RETRY_BASE, retry_cap: float = RETRY_CAP,
                 critical_attempts: int = CRITICAL_ATTEMPTS):
        self._setting = setting
        self._secrets = secrets
        self._telegram_transport = telegram or telegram_transport
        self._discord_transport = discord or discord_transport
        options = {"retry_base": retry_base, "retry_cap": retry_cap, "critical_attempts": critical_attempts}
        self.channels = {
            "telegram": _Channel("telegram", self._send_telegram, max_queue, **options),
            "discord": _Channel("discord", self._send_discord, max_queue, **options),
        }
        self.refresh_configuration()

    def refresh_configuration(self) -> None:
        self._configured = (bool(self._telegram_target()), bool(self._discord_target()))

    def _secret(self, key: str) -> str | None:
        try:
            return self._secrets.get(key)
        except Exception:
            return None

    def _telegram_target(self):
        token = self._secret("telegram-bot-token")
        chat = self._setting("telegram_chat_id")
        return (token, chat) if token and chat and self._setting("telegram_enabled") else None

    def _discord_target(self):
        hook = self._secret("discord-webhook-url")
        return hook if hook and self._setting("discord_enabled") else None

    def _send_telegram(self, text: str) -> bool | None:
        target = self._telegram_target()
        if not target:
            return None
        return bool(self._telegram_transport(target[0], target[1], text))

    def _send_discord(self, text: str) -> bool | None:
        hook = self._discord_target()
        if not hook:
            return None
        return bool(self._discord_transport(hook, text))

    def notify(self, kind: str, title: str, message: str = "", *, severity: str = "info") -> None:
        text = f"[DKTC_NEU] {title}" + (f"\n{message}" if message else "")
        critical = severity == "critical"
        telegram, discord = self._configured
        if telegram:
            self.channels["telegram"].put(text, critical, kind)
        if discord:
            self.channels["discord"].put(text, critical, kind)

    def test(self, timeout: float = 15.0) -> list[dict]:
        results = [{"channel": "Trình duyệt + Âm thanh", "ok": True,
                    "detail": "Giao diện tự phát thông báo khi nhận sự kiện; cho phép thông báo trong trình duyệt."}]
        text = f"[DKTC_NEU] Tin thử lúc {time.strftime('%H:%M:%S')}"
        for name, target, send in (("Telegram", self._telegram_target(), self._send_telegram),
                                   ("Discord", self._discord_target(), self._send_discord)):
            if not target:
                results.append({"channel": name, "ok": False, "detail": "Chưa cấu hình hoặc đang tắt"})
                continue
            out: list = []
            th = threading.Thread(target=lambda out=out, send=send: out.append(_safe(send, text)), daemon=True)
            th.start()
            th.join(timeout)
            ok = bool(out and out[0])
            results.append({"channel": name, "ok": ok, "detail": "Đã gửi" if ok else ("Quá thời gian" if not out else "Gửi lỗi")})
        return results

    def stats(self) -> dict:
        return {name: dict(ch.stats) for name, ch in self.channels.items()}

    def stop(self) -> None:
        for ch in self.channels.values():
            ch.stop()
        for ch in self.channels.values():
            ch._thread.join(timeout=2.0)


def _safe(fn, *args) -> bool:
    try:
        return bool(fn(*args))
    except Exception:
        return False
