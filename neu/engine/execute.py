from __future__ import annotations

import logging
import time

from neu import evidence
from neu.auth import AuthLocked, AuthRejected
from neu.mutations import classify_write_response, normalize_course_key
from neu.portal import PortalAmbiguous, PortalNotAllowed, PortalNotSent
from neu.registrar import write_request
from neu.store import new_id

log = logging.getLogger("neu.execute")

REJECTION_TEXT = {
    "full": "Lớp học phần đã đủ số lượng.",
    "over_credit": "Số tín chỉ đã vượt quá giới hạn.",
    "already": "Portal báo môn đã đăng ký.",
    "conflict": "Portal báo trùng lịch hoặc trùng môn.",
    "forbidden": "Portal không cho phép lệnh (HTTP 403).",
    "unauthorized": "Phiên đăng nhập bị từ chối (HTTP 401).",
    "fail_200": "Portal báo thất bại trong phản hồi HTTP 200.",
}
MAX_TRANSIENT_RETRIES = 5
READBACK_WINDOW = 2.0


class Blocked(Exception):
    pass


class WriteExecutor:
    def __init__(self, rt, *, readback_window: float = READBACK_WINDOW):
        self.rt = rt
        self.readback_window = readback_window

    def run(self, *, action: str, objs: list[dict], target: dict, item_id: str | None, trigger: str,
            courses: list[str], parent_attempt_id: str | None = None, authorize=None,
            reservation: dict | None = None, attempt_id: str | None = None, lock_held: bool = False,
            verify: bool = True, old_class_id: str | None = None, swap_target_class_id: str | None = None,
            rollback_credits: float | None = None) -> dict:
        rt = self.rt
        attempt_id = attempt_id or new_id("att")
        turn, program, semester = rt.registered_context()
        attempt = {
            "attempt_id": attempt_id, "parent_attempt_id": parent_attempt_id, "item_id": item_id,
            "class_id": target["class_id"], "course_id": target.get("course_id"),
            "regist_type": target.get("regist_type"), "action": action, "trigger": trigger,
            "intent_at": time.time(), "fired_at": None, "outcome": None, "outcome_at": None, "reconciled": False,
            "reason": None, "http_status": None, "latency_ms": None, "turn_id": turn,
            "semester_key": semester, "program_id": program,
            "old_class_id": old_class_id, "swap_target_class_id": swap_target_class_id,
            "rollback_credits": rollback_credits,
        }
        if not lock_held and not rt.locks.try_acquire(attempt_id, item_id=item_id, courses=courses):
            return self._blocked(attempt, "Đang có lệnh ghi khác cho mục hoặc môn này (khóa theo mục và mã môn).")
        try:
            try:
                keys = {normalize_course_key(course) for course in courses}
                if any((item_id and a.get("item_id") == item_id or
                        a.get("semester_key") == semester and
                        normalize_course_key(a.get("course_id"), a.get("class_id")) in keys)
                       for a in rt.reconciler.pending()):
                    return self._blocked(attempt, "Có lệnh chưa đối soát cho mục hoặc môn này.")
                if reservation is not None:
                    rt.reservations.reserve(attempt_id, **reservation)
                rt.store.insert_attempt(attempt)
                rt.publish("attempt", rt.attempt_view(attempt))
                outcome = self._send(attempt, action, objs, authorize, verify, old_class_id=old_class_id)
            except Exception as e:
                log.exception("lệnh ghi lỗi bất ngờ")
                outcome = {"outcome": "unconfirmed" if attempt.get("fired_at") else "blocked",
                           "reason": f"lỗi nội bộ: {type(e).__name__}"}
            attempt.update(outcome)
            attempt["outcome_at"] = time.time() if attempt["outcome"] != "sent" else None
            row = {k: attempt[k] for k in ("turn_id", "fired_at", "outcome", "outcome_at", "reason", "http_status",
                                           "latency_ms", "response") if k in attempt}
            if row.get("outcome") == "sent":
                row["outcome"] = None
            rt.store.update_attempt(attempt_id, **row)
            reply = attempt.pop("reply", None)
            if reply is not None or attempt.get("fired_at"):
                evidence.record_write(rt.store, attempt, reply)
            if attempt["outcome"] not in ("unconfirmed", "sent"):
                rt.reservations.release(attempt_id)
        finally:
            if not lock_held:
                rt.locks.release(attempt_id)
        view = rt.attempt_view(attempt)
        if view["outcome"] == "sent":
            view["outcome"] = None
        rt.publish("attempt", view)
        return attempt

    def _blocked(self, attempt: dict, reason: str) -> dict:
        self.rt.reservations.release(attempt["attempt_id"])
        attempt.update({"outcome": "blocked", "outcome_at": time.time(), "reason": reason})
        self.rt.store.insert_attempt(attempt)
        self.rt.publish("attempt", self.rt.attempt_view(attempt))
        return attempt

    def _send(self, attempt: dict, action: str, objs: list[dict], authorize, verify: bool = True,
              old_class_id: str | None = None) -> dict:
        rt = self.rt
        relogged = False
        transient = 0
        turn, program, semester = (attempt[k] for k in ("turn_id", "program_id", "semester_key"))
        session = rt.session

        def check_context() -> None:
            if rt._stopping.is_set():
                raise Blocked("Ứng dụng đang dừng.")
            if session is not rt.session or (turn, program, semester) != rt.registered_context():
                raise Blocked("Đợt, chương trình hoặc học kỳ vừa đổi trong lúc chuẩn bị gửi.")

        def mark_fired(ts: float) -> None:
            rt.store.update_attempt(attempt["attempt_id"], fired_at=ts, turn_id=turn)
            attempt["fired_at"] = ts
            attempt["seat_sample"] = rt.seat_signature(attempt["class_id"])

        while True:
            try:
                check_context()
                token = session.token()
                check_context()
                allowed, reason = rt.gate.allows(action, semester, attempt["regist_type"] or "")
                if not allowed:
                    raise Blocked(f"Cổng chưa cho phép lệnh ghi: {reason}")
                if authorize:
                    authorize()
                endpoint, query, body = write_request(action, objs, turn_id=turn, study_program_id=program,
                                                      regist_type=attempt["regist_type"])
            except Blocked as e:
                return {"outcome": "blocked", "reason": str(e)}
            except (AuthLocked, AuthRejected) as e:
                return {"outcome": "blocked", "reason": f"Không đăng nhập lại được: {e}"}
            except PortalNotAllowed as e:
                return {"outcome": "blocked", "reason": str(e)}
            except PortalNotSent as e:
                return {"outcome": "blocked", "reason": f"Không lấy được token: {e}"}
            def check_ready() -> None:
                check_context()
                ok_now, why_now = rt.gate.allows(action, semester, attempt["regist_type"] or "")
                if not ok_now:
                    raise Blocked(f"Cổng chưa cho phép lệnh ghi: {why_now}")
                if authorize:
                    authorize()

            try:
                resp = rt.portal.send("POST", endpoint, params=query, json=body, token=token, purpose="write",
                                      budget_wait=30.0, on_sent=mark_fired, pre_send=check_ready,
                                      auto=(attempt.get("trigger") != "manual"))
            except Blocked as e:
                attempt["fired_at"] = None
                return {"outcome": "blocked", "reason": str(e)}
            except PortalNotAllowed as e:
                attempt["fired_at"] = None
                return {"outcome": "blocked", "reason": str(e)}
            except PortalNotSent as e:
                attempt["fired_at"] = None
                if e.reason == "connect" and transient < MAX_TRANSIENT_RETRIES:
                    transient += 1
                    time.sleep(min(2.0, 0.2 * transient))
                    continue
                return {"outcome": "blocked", "reason": f"Lệnh chưa rời máy: {e}"}
            except PortalAmbiguous as e:
                attempt.pop("reply", None)
                return {"outcome": "unconfirmed", "reason": f"Đã gửi nhưng không có phản hồi tin được ({e}). Đang đối soát."}
            attempt["reply"] = resp
            if resp.status == 401 and not relogged:
                relogged = True
                session.auth.invalidate(token)
                continue
            message = resp.message
            label, kind = classify_write_response(resp.status, message, json_ok=resp.json_ok)
            base = {"http_status": resp.status, "latency_ms": resp.latency_ms, "response": None, "kind": kind}
            if label == "retry":
                if transient < MAX_TRANSIENT_RETRIES:
                    transient += 1
                    continue
                return {**base, "outcome": "blocked", "reason": f"Portal trả 429 quá {MAX_TRANSIENT_RETRIES} lần."}
            if label == "rejected":
                reason = REJECTION_TEXT.get(kind, f"Portal từ chối với thông báo chưa nhận diện (HTTP {resp.status}).")
                rt.store.record_evidence("rejection", {"action": action, "class_id": attempt["class_id"],
                                                       "status": resp.status, "reason": reason,
                                                       "kind": kind, "attempt_id": attempt["attempt_id"]})
                return {**base, "outcome": "rejected", "reason": reason, "response": reason}
            if label == "unconfirmed":
                return {**base, "outcome": "unconfirmed",
                        "reason": f"HTTP {resp.status} sau khi gửi: chưa rõ kết quả, đang đối soát. Không gửi lại."}
            if not verify:
                return {**base, "outcome": "sent", "reason": None}
            return {**base, **self._verify(attempt, action, objs, old_class_id=old_class_id)}

    def expected_present(self, action: str, attempt: dict, objs: list[dict],
                         old_class_id: str | None = None) -> tuple[set[str], set[str]]:
        if action == "regist":
            return {attempt["class_id"]}, set()
        if action == "remove":
            return set(), {attempt["class_id"]}
        return {attempt["class_id"]}, {old_class_id} if old_class_id else set()

    def _verify(self, attempt: dict, action: str, objs: list[dict], old_class_id: str | None = None) -> dict:
        must, gone = self.expected_present(action, attempt, objs, old_class_id=old_class_id)
        deadline = attempt["fired_at"] + self.readback_window
        after = attempt["fired_at"]
        last_err = None
        while not self.rt._stopping.is_set():
            snap = self.rt.registered_sync.fresh(after)
            att_turn = attempt.get("turn_id")
            if snap.valid and (str(att_turn) != str(snap.turn_id) or snap.context != self.rt.registered_context()
                               or snap.context[1:] != (attempt["program_id"], attempt["semester_key"])):
                return {"outcome": "unconfirmed",
                        "reason": f"Đợt đã đổi ({att_turn} → {snap.turn_id}) trước khi đọc lại xác nhận;"
                                  " không kết luận tự động."}
            if snap.valid and must <= snap.ids and not (gone & snap.ids):
                return {"outcome": "verified", "reason": None}
            if not snap.valid:
                last_err = snap.error
            if time.time() >= deadline:
                break
            after = snap.started_at + 0.001
            self.rt._stopping.wait(0.1)
        why = ("ứng dụng đang dừng" if self.rt._stopping.is_set()
               else f"readback lỗi ({last_err})" if last_err else "readback chưa thấy kết quả")
        return {"outcome": "unconfirmed", "reason": f"HTTP 200 nhưng {why}. Đang đối soát; không gửi lại."}
