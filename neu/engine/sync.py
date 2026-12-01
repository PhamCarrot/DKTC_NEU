from __future__ import annotations

import logging
import threading
import time

from neu import adapter, schedule
from neu.engine.budget import PRIO_READBACK

log = logging.getLogger("neu.sync")


class Snapshot:
    def __init__(self, *, started_at: float, valid: bool, rows: list[dict] | None = None, http_status: int | None = None,
                 error: str | None = None, turn_id: str | None = None):
        self.started_at = started_at
        self.valid = valid
        self.rows = rows or []
        self.http_status = http_status
        self.error = error
        self.turn_id = turn_id
        self.ids = {r["class_id"] for r in self.rows}


class RegisteredSync:
    def __init__(self, rt, *, max_rate: float = 2.0):
        self.rt = rt
        self.min_gap = 1.0 / max_rate
        self._lock = threading.Lock()
        self.last: Snapshot | None = None
        self._last_request_at = 0.0
        self.read_count = 0

    def fresh(self, after: float) -> Snapshot:
        with self._lock:
            if self.last is not None and self.last.valid and self.last.started_at >= after:
                return self.last
            gap = self._last_request_at + self.min_gap - time.time()
            if gap > 0:
                time.sleep(gap)
            snap = self._read()
            self.last = snap
            return snap

    def read_now(self) -> Snapshot:
        return self.fresh(time.time())

    def _read(self) -> Snapshot:
        rt = self.rt
        started = time.time()
        self._last_request_at = started
        gate = rt.gate_state()
        turn = gate.get("turn_id")
        key = rt.semester_key()
        if gate["status"] != "open" or not turn or rt.session is None:
            snap = Snapshot(started_at=started, valid=False, error="Cổng chưa mở: portal chỉ trả lớp đã đăng ký khi đợt mở.")
            rt.store.record_sync("registered", ok=False, semester_key=key, error=snap.error, ts=started)
            return snap
        payload = rt.gate.payload() or {}
        p1 = payload.get("RandID") or rt.store.get_setting("login_id") or "1"
        self.read_count += 1
        try:
            r = rt.session.read("POST", adapter.EP_REGISTED, json={adapter.P1: str(p1), adapter.P2: str(turn)},
                                priority=PRIO_READBACK)
        except Exception as e:
            snap = Snapshot(started_at=started, valid=False, error=str(e), turn_id=turn)
            rt.store.record_sync("registered", ok=False, semester_key=key, error=snap.error, ts=started)
            return snap
        rows = r.data.get(adapter.F_REGISTED_ROWS) if r.json_ok and isinstance(r.data, dict) else None
        if r.status != 200 or not adapter.registered_rows_valid(rows):
            err = f"HTTP {r.status}" + ("" if r.json_ok else " (không phải JSON)") + ("" if r.status != 200 else ", Rows sai cấu trúc")
            snap = Snapshot(started_at=started, valid=False, http_status=r.status, error=err, turn_id=turn)
            rt.store.record_sync("registered", ok=False, http_status=r.status, semester_key=key, error=err, ts=started)
            return snap
        if rt.gate_state().get("turn_id") != turn:
            snap = Snapshot(started_at=started, valid=False, http_status=200, error="Đợt đổi trong lúc đọc", turn_id=turn)
            rt.store.record_sync("registered", ok=False, http_status=200, semester_key=key, error=snap.error, ts=started)
            return snap
        norm = [self._normalize(row) for row in rows]
        snap = Snapshot(started_at=started, valid=True, rows=norm, http_status=200, turn_id=turn)
        rt.store.record_sync("registered", ok=True, http_status=200, row_count=len(norm), semester_key=key, ts=started)
        rt.apply_registered(snap)
        return snap

    def _normalize(self, row: dict) -> dict:
        cid = row[adapter.F_REGISTED_CLASS_ID].strip()
        slots, ok = schedule.parse(row.get(adapter.F_SCHEDULES))
        rtype = row.get("RegistType")
        if not rtype:
            known = self.rt.find_class(cid)
            rtype = (known["regist_type"] or None) if known else self.rt._option_regist_type(cid)
        course_id = row.get(adapter.F_STUDY_UNIT) or row.get(adapter.F_STUDY_UNIT_ALT) or row.get(adapter.F_CLASS_ID)
        return {"class_id": cid, "course_id": course_id, "regist_type": rtype,
                "credits": row.get(adapter.F_CREDITS), "slots": slots, "parse_ok": ok, "raw": row}
