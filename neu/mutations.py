from __future__ import annotations

import re
import threading
from dataclasses import dataclass

from neu import adapter as _adapter


def normalize_course_key(course: str | None, class_id: str | None = None) -> str:
    value = str(course or "").strip()
    if not value and class_id:
        m = re.match(r"^(.*)_\d{1,2}$", str(class_id))
        value = m.group(1) if m else str(class_id)
    return value.upper()


class WriteLocks:

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict[str, str] = {}
        self._courses: dict[str, str] = {}

    def try_acquire(self, owner: str, *, item_id: str | None, courses: list[str]) -> bool:
        keys = [normalize_course_key(c) for c in courses if c]
        with self._lock:
            if item_id and self._items.get(item_id, owner) != owner:
                return False
            if any(self._courses.get(k, owner) != owner for k in keys):
                return False
            if item_id:
                self._items[item_id] = owner
            for k in keys:
                self._courses[k] = owner
            return True

    def release(self, owner: str) -> None:
        with self._lock:
            self._items = {k: v for k, v in self._items.items() if v != owner}
            self._courses = {k: v for k, v in self._courses.items() if v != owner}

    def busy_item(self, item_id: str) -> bool:
        with self._lock:
            return item_id in self._items

    def busy_course(self, course: str) -> bool:
        with self._lock:
            return normalize_course_key(course) in self._courses


@dataclass
class Reservation:
    key: str
    course: str
    credits: float
    slots: list
    parse_ok: bool
    item_id: str | None = None


class ReservationBook:

    def __init__(self):
        self._lock = threading.Lock()
        self._res: dict[str, Reservation] = {}

    def _check_locked(self, *, course: str, credits: float | None, slots: list, parse_ok: bool,
                      used: float | None, cap: float | None, ignore: str | None = None) -> str | None:
        from neu import schedule as _schedule
        key = normalize_course_key(course)
        others = [r for k, r in self._res.items() if k != ignore]
        for r in others:
            if normalize_course_key(r.course) == key:
                return f"đang có lệnh khác cho môn {r.course}"
            self_empty = parse_ok and not slots
            other_empty = r.parse_ok and not r.slots
            if self_empty or other_empty:
                continue
            if not parse_ok or not r.parse_ok:
                return "lịch không đọc được, không chứng minh được không trùng với lệnh đang bay"
            if _schedule.overlap_weeks(slots, r.slots):
                return f"trùng giờ với lệnh đang bay cho {r.course}"
        if cap is not None:
            if used is None:
                return "chưa xác nhận được số tín chỉ đã đăng ký"
            if credits is None:
                return "không rõ số tín chỉ của lớp, không chứng minh được không vượt trần"
            reserved = sum(r.credits for r in others)
            if used + reserved + credits > cap:
                return f"vượt trần tín chỉ: {used:g} đã dùng + {reserved:g} đang giữ chỗ + {credits:g} > {cap:g}"
        return None

    def check(self, *, course: str, credits: float | None, slots: list, parse_ok: bool,
              used: float | None, cap: float | None, ignore: str | None = None) -> str | None:
        with self._lock:
            return self._check_locked(course=course, credits=credits, slots=slots, parse_ok=parse_ok,
                                      used=used, cap=cap, ignore=ignore)

    def try_reserve(self, key: str, *, course: str, credits: float | None, slots: list, parse_ok: bool,
                    used: float | None, cap: float | None, item_id: str | None = None,
                    ignore: str | None = None) -> str | None:
        with self._lock:
            why = self._check_locked(course=course, credits=credits, slots=slots, parse_ok=parse_ok,
                                     used=used, cap=cap, ignore=ignore)
            if why is not None:
                return why
            self._res[key] = Reservation(key, course, float(credits or 0), list(slots or []), bool(parse_ok), item_id)
            return None

    def reserve(self, key: str, *, course: str, credits: float | None, slots: list, parse_ok: bool,
                item_id: str | None = None) -> None:
        with self._lock:
            self._res[key] = Reservation(key, course, float(credits or 0), list(slots or []), bool(parse_ok), item_id)

    def release(self, key: str) -> None:
        with self._lock:
            self._res.pop(key, None)

    def total_credits(self) -> float:
        with self._lock:
            return sum(r.credits for r in self._res.values())

    def entries(self) -> list[Reservation]:
        with self._lock:
            return list(self._res.values())


def classify_write_response(status: int | None, message: str, *, json_ok: bool = True) -> tuple[str, str]:
    if status == 200:
        kind = _adapter.classify_rejection(message)
        if kind != "unknown":
            return "rejected", kind
        if _adapter.success_body_says_failure(message):
            return "rejected", "fail_200"
        return "ok", "ok"
    if status == 429:
        return "retry", "rate_limited"
    if status == 401:
        return "rejected", "unauthorized"
    if status == 403:
        return "rejected", "forbidden"
    if status is not None and 400 <= status < 500:
        return "rejected", _adapter.classify_rejection(message)
    if status is not None and 300 <= status < 400:
        return "unconfirmed", "redirect"
    return "unconfirmed", "server"
