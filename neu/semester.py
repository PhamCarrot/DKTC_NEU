from __future__ import annotations

import logging
import threading
import time
from typing import Any

from neu import adapter

log = logging.getLogger("neu.semester")

QUOTA_MAX_AGE = 10.0
FLAG_REGIST = ("RegistAble", "IsInsert")
FLAG_REMOVE = ("RegistAble", "IsDelete")
FLAG_TRANSFER = ("RegistAble", "IsTranfer")
TYPE_FLAGS = {t["code"]: t["map_id"] for t in adapter.REGIST_TYPES}
QUOTA_FLAGS = (*FLAG_REGIST, "IsDelete", "IsTranfer", "isChanDSSVDK")


def make_key(turn_id: Any, year_study: Any, term_id: Any) -> str:
    return "|".join(str(x or "").strip() for x in (turn_id, year_study, term_id))


def payload_key(payload: dict | None) -> str | None:
    if not isinstance(payload, dict):
        return None
    turn = payload.get(adapter.F_QUOTA_TURN_ID)
    year = payload.get(adapter.F_QUOTA_YEAR)
    term = payload.get(adapter.F_QUOTA_TERM)
    if turn is None or year is None or term is None:
        return None
    if not str(turn).strip() or not str(year).strip() or not str(term).strip():
        return None
    return make_key(turn, year, term)


def plan_semester_key(year_study, term_id) -> str | None:
    if not year_study or not term_id:
        return None
    return f"{str(year_study).strip()}|{str(term_id).strip()}"


def _explicit_false(payload: dict, flags) -> list[str]:
    return [f for f in flags if payload.get(f) is not None and not payload.get(f)]


class GateTracker:

    def __init__(self, *, max_age: float = QUOTA_MAX_AGE, clock=time.time):
        self._lock = threading.RLock()
        self.max_age = float(max_age)
        self._clock = clock
        self.last_observed_at: float | None = None
        self.last_http: int | None = None
        self.last_kind = "unknown"
        self.last_error: str | None = None
        self.last_payload: dict | None = None
        self.last_live_at: float | None = None
        self.open_turn: str | None = None
        self.open_semester: str | None = None
        self.latched: str | None = None
        self.change_details: dict | None = None
        self._last_status: str | None = None

    def observe(self, *, http_status: int | None, payload: dict | None = None, error: str | None = None,
                plan_semester: str | None = None, has_unconfirmed: bool = False) -> dict:
        now = self._clock()
        with self._lock:
            previous = self._last_status
            previous_payload = self.last_payload or {}
            self.last_observed_at = now
            self.last_http = http_status
            latched_now = False
            turn_rollover = None
            if error is not None:
                self.last_kind, self.last_error = "error", str(error)[:240]
            elif http_status == 204:
                self.last_kind, self.last_error, self.last_payload = "empty", None, None
                self.open_turn = None
                self.open_semester = None
            elif http_status == 200 and isinstance(payload, dict) and payload_key(payload):
                self.last_kind, self.last_error, self.last_payload = "live", None, dict(payload)
                self.last_live_at = now
                if self._status(plan_semester, now)["status"] == "open":
                    turn = str(payload.get(adapter.F_QUOTA_TURN_ID)).strip()
                    if self.open_turn is not None and (turn, plan_semester) != (self.open_turn, self.open_semester):
                        change = {"from_turn": self.open_turn, "to_turn": turn, "ts": now}
                        if plan_semester == self.open_semester and not has_unconfirmed:
                            turn_rollover = change
                        else:
                            self.latched = "turn_changed"
                            self.change_details = change
                            latched_now = True
                    if not latched_now:
                        self.open_turn = turn
                        self.open_semester = plan_semester
            else:
                self.last_kind = "invalid"
                self.last_error = f"quota HTTP {http_status} không hợp lệ hoặc thiếu IdDot/YearStudy/TermID"
                self.last_payload = payload if isinstance(payload, dict) else None
            status = self._status(plan_semester, now)["status"]
            current_payload = self.last_payload or {}
            self._last_status = status
            return {"status": status, "previous": previous, "changed": status != previous,
                    "flags_changed": any(previous_payload.get(f) != current_payload.get(f) for f in QUOTA_FLAGS),
                    "opened": status == "open" and previous != "open", "latched_now": latched_now,
                    "turn_rollover": turn_rollover}

    def acknowledge(self, plan_semester: str | None) -> None:
        with self._lock:
            self.latched = None
            self.change_details = None
            self.open_turn = None
            self.open_semester = None
            if self.last_payload and self._status(plan_semester, self._clock())["status"] == "open":
                self.open_turn = str(self.last_payload.get(adapter.F_QUOTA_TURN_ID)).strip()
                self.open_semester = plan_semester

    def quota_semester(self) -> str | None:
        with self._lock:
            p = self.last_payload
            return plan_semester_key(p.get(adapter.F_QUOTA_YEAR), p.get(adapter.F_QUOTA_TERM)) if p else None

    def turn_id(self) -> str | None:
        with self._lock:
            p = self.last_payload
            return str(p.get(adapter.F_QUOTA_TURN_ID)).strip() if p else None

    def payload(self) -> dict | None:
        with self._lock:
            return dict(self.last_payload) if self.last_payload else None

    def _status(self, plan_semester: str | None, now: float) -> dict:
        p = self.last_payload if self.last_kind == "live" else None
        age = (now - self.last_live_at) if self.last_live_at is not None else None
        stale = self.last_kind == "live" and age is not None and age > self.max_age
        allow = {"regist": False, "remove": False, "transfer": False}
        if self.latched:
            d = self.change_details or {}
            status, reason = self.latched, (
                f"Đợt đổi {d.get('from_turn')}→{d.get('to_turn')} khi cổng đang mở;"
                " khóa mọi lệnh tự động tới khi bạn xác nhận.")
        elif self.last_kind == "empty":
            status, reason = "closed", "Quota trả HTTP 204, cổng đăng ký chưa mở."
        elif self.last_kind in ("error", "invalid", "unknown") or p is None:
            status = "unknown"
            reason = ("Chưa đọc quota lần nào." if self.last_kind == "unknown"
                      else f"Không đọc được quota: {self.last_error}. Khóa lệnh ghi tới khi đọc lại được.")
        elif stale:
            status, reason = "unknown", f"Quota đã cũ {age:.0f} giây (quá {self.max_age:.0f}s). Khóa lệnh ghi."
        else:
            q_sem = plan_semester_key(p.get(adapter.F_QUOTA_YEAR), p.get(adapter.F_QUOTA_TERM))
            turn = p.get(adapter.F_QUOTA_TURN_ID)
            if plan_semester is None or q_sem != plan_semester:
                status = "semester_mismatch"
                reason = (f"Quota thuộc {p.get(adapter.F_QUOTA_TERM)} {p.get(adapter.F_QUOTA_YEAR)}, khác học kỳ đang"
                          " soạn. Không gửi lệnh nào cho tới khi bạn xác nhận.")
            elif _explicit_false(p, FLAG_REGIST):
                status = "not_open_yet"
                reason = f"Có quota đợt {turn} nhưng {', '.join(_explicit_false(p, FLAG_REGIST))} = false."
            elif p.get("isChanDSSVDK"):
                status = "not_open_yet"
                reason = f"Có quota đợt {turn} nhưng đang bật cờ chặn (isChanDSSVDK=true)."
            else:
                status = "open"
                reason = f"Cổng đang mở (Đợt {turn} · {p.get(adapter.F_QUOTA_TERM)} {p.get(adapter.F_QUOTA_YEAR)})."
                allow = {"regist": True,
                         "remove": not _explicit_false(p, FLAG_REMOVE),
                         "transfer": not _explicit_false(p, FLAG_TRANSFER)}
        return {"status": status, "reason": reason, "allow": allow, "stale": bool(stale), "age": age}

    def state(self, plan_semester: str | None) -> dict:
        now = self._clock()
        with self._lock:
            st = self._status(plan_semester, now)
            p = self.last_payload or {}
            turn = p.get(adapter.F_QUOTA_TURN_ID)
            return {
                "status": st["status"],
                "turn_id": str(turn) if turn is not None else None,
                "year_study": p.get(adapter.F_QUOTA_YEAR),
                "term_id": p.get(adapter.F_QUOTA_TERM),
                "regist_able": p.get("RegistAble"),
                "is_insert": p.get("IsInsert"),
                "is_delete": p.get("IsDelete"),
                "is_transfer": p.get("IsTranfer"),
                "is_chan_dssvdk": p.get("isChanDSSVDK"),
                "begin_date": p.get(adapter.F_QUOTA_BEGIN),
                "end_date": p.get(adapter.F_QUOTA_END),
                "last_checked_at": self.last_observed_at,
                "age_seconds": round(now - self.last_observed_at, 2) if self.last_observed_at else None,
                "stale": st["stale"],
                "change_details": dict(self.change_details) if self.change_details else None,
                "reason": st["reason"],
                "allow": st["allow"],
            }

    def disabled_type_flag(self, regist_type: str) -> str | None:
        flag = TYPE_FLAGS.get((regist_type or adapter.DEFAULT_REGIST_TYPE).strip().upper())
        with self._lock:
            if flag and self.last_kind == "live" and _explicit_false(self.last_payload, (flag,)):
                return flag
            return None

    def allows(self, action: str, plan_semester: str | None, regist_type: str | None = None) -> tuple[bool, str]:
        now = self._clock()
        with self._lock:
            st = self._status(plan_semester, now)
            allowed = bool(st["allow"].get(action))
            if st["status"] == "open" and not allowed:
                if action == "remove":
                    return False, "Đợt hiện tại tắt quyền hủy lớp (IsDelete=false)."
                if action == "transfer":
                    return False, "Đợt hiện tại tắt quyền chuyển nhóm (IsTranfer=false)."
            if allowed and action in ("regist", "transfer") and regist_type is not None:
                flag = self.disabled_type_flag(regist_type)
                if flag:
                    return False, f"Đợt hiện tại tắt loại đăng ký {regist_type or adapter.DEFAULT_REGIST_TYPE} ({flag}=false)."
            return allowed, st["reason"]
