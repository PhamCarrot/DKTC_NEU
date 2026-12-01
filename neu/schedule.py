from __future__ import annotations

import re

_SEGMENT = re.compile(
    r"^\s*(?:Thứ\s*)?(?P<day>\d|CN|Chủ\s*Nhật)\s*,\s*"
    r"tiết\s*(?P<periods>\d+(?:\s*-\s*\d+)?(?:\s*,\s*\d+(?:\s*-\s*\d+)?)*)\s*,\s*"
    r"tuần\s*(?P<weeks>\d+(?:\s*-\s*\d+)?(?:\s*,\s*\d+(?:\s*-\s*\d+)?)*)"
    r"\s*(?:,\s*(?P<room>.*?))?\s*$",
    re.IGNORECASE,
)
_RANGE = re.compile(r"^\s*(\d+)\s*(?:-\s*(\d+))?\s*$")
MAX_PERIOD = 16
MAX_WEEK = 60


def _expand(text: str, upper: int) -> list[int] | None:
    out: set[int] = set()
    for part in text.split(","):
        m = _RANGE.match(part)
        if not m:
            return None
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        if a < 1 or b < a or b > upper:
            return None
        out.update(range(a, b + 1))
    return sorted(out)


def parse(schedule_raw) -> tuple[list[dict], bool]:
    text = str(schedule_raw or "").strip()
    if not text:
        return [], True
    slots: list[dict] = []
    for seg in text.split(";"):
        if not seg.strip():
            continue
        m = _SEGMENT.match(seg)
        if not m:
            return slots, False
        raw_day = m.group("day").strip().lower()
        day = 8 if raw_day.startswith(("cn", "chủ")) else int(raw_day)
        if not 2 <= day <= 8:
            return slots, False
        weeks_text, room = m.group("weeks"), (m.group("room") or "").strip()
        if not room:
            head, sep, tail = weeks_text.rpartition(",")
            if sep and tail.strip().isdigit() and int(tail) > MAX_WEEK:
                weeks_text, room = head, tail.strip()
        periods = _expand(m.group("periods"), MAX_PERIOD)
        weeks = _expand(weeks_text, MAX_WEEK)
        if not periods or not weeks:
            return slots, False
        slots.append({"day": day, "periods": periods, "weeks": weeks, "room": room})
    return slots, bool(slots)


def slot_overlap_weeks(a: dict, b: dict) -> list[int]:
    if a.get("day") != b.get("day") or not set(a.get("periods") or ()) & set(b.get("periods") or ()):
        return []
    return sorted(set(a.get("weeks") or ()) & set(b.get("weeks") or ()))


def overlap_weeks(a_slots: list[dict], b_slots: list[dict]) -> list[int]:
    weeks: set[int] = set()
    for a in a_slots or ():
        for b in b_slots or ():
            weeks.update(slot_overlap_weeks(a, b))
    return sorted(weeks)


def conflict_state(a: dict, b: dict) -> str:
    if not a.get("parse_ok") or not b.get("parse_ok"):
        if (a.get("parse_ok") and not (a.get("slots") or [])) or (b.get("parse_ok") and not (b.get("slots") or [])):
            return "clear"
        return "unknown"
    return "conflict" if overlap_weeks(a.get("slots") or [], b.get("slots") or []) else "clear"


def format_weeks(weeks: list[int]) -> str:
    if not weeks:
        return ""
    ws = sorted(set(weeks))
    parts, start, prev = [], ws[0], ws[0]
    for w in ws[1:]:
        if w == prev + 1:
            prev = w
            continue
        parts.append(f"{start}" if start == prev else f"{start}-{prev}")
        start = prev = w
    parts.append(f"{start}" if start == prev else f"{start}-{prev}")
    return "T" + ",".join(parts)
