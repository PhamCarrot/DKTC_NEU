from __future__ import annotations

import logging
import threading
import time

from neu import adapter
from neu.auth import AuthLocked, AuthRejected
from neu.mutations import classify_write_response
from neu.portal import PortalAmbiguous, PortalNotAllowed, PortalNotSent
from neu.registrar import write_request
from neu.store import new_id

log = logging.getLogger("neu.execute")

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
            verify: bool = True) -> dict:
        rt = self.rt
        attempt_id = attempt_id or new_id("att")
        attempt = {
            "attempt_id": attempt_id, "parent_attempt_id": parent_attempt_id, "item_id": item_id,
            "class_id": target["class_id"], "course_id": target.get("course_id"),
            "regist_type": target.get("regist_type"), "action": action, "trigger": trigger,
            "intent_at": time.time(), "fired_at": None, "outcome": None, "outcome_at": None, "reconciled": False,
            "reason": None, "http_status": None, "latency_ms": None, "turn_id": rt.gate.turn_id(),
            "semester_key": rt.semester_key(),
        }
        if not lock_held and not rt.locks.try_acquire(attempt_id, item_id=item_id, courses=courses):
            return self._blocked(attempt, "Đang có lệnh ghi khác cho mục hoặc môn này (khóa theo mục và mã môn).")
        try:
            if reservation is not None:
                rt.reservations.reserve(attempt_id, **reservation)
            rt.store.insert_attempt(attempt)
            rt.publish("attempt", rt.attempt_view(attempt))
            outcome = self._send(attempt, action, objs, authorize, verify)
        except Exception as e:
            log.exception("lệnh ghi lỗi bất ngờ")
            outcome = {"outcome": "unconfirmed" if attempt.get("fired_at") else "blocked",
                       "reason": f"lỗi nội bộ: {type(e).__name__}"}
        finally:
            if not lock_held:
                rt.locks.release(attempt_id)
        attempt.update(outcome)
        attempt["outcome_at"] = time.time() if attempt["outcome"] != "sent" else None
        row = {k: attempt[k] for k in ("fired_at", "outcome", "outcome_at", "reason", "http_status", "latency_ms",
                                       "response") if k in attempt}
        if row.get("outcome") == "sent":
            row["outcome"] = None
        rt.store.update_attempt(attempt_id, **row)
        if attempt["outcome"] not in ("unconfirmed", "sent"):
            rt.reservations.release(attempt_id)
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

    def _send(self, attempt: dict, action: str, objs: list[dict], authorize, verify: bool = True) -> dict:
        rt = self.rt
        relogged = False
        transient = 0

        def mark_fired(ts: float) -> None:
            attempt["fired_at"] = ts

        while True:
            try:
                token = rt.session.token()
                allowed, reason = rt.gate.allows(action, rt.semester_key())
                if not allowed:
                    raise Blocked(f"Cổng chưa cho phép lệnh ghi: {reason}")
                if authorize:
                    authorize()
                turn = rt.gate.turn_id()
                endpoint, query, body = write_request(action, objs, turn_id=turn, study_program_id=rt.program_id(),
                                                      regist_type=attempt["regist_type"])
            except Blocked as e:
                return {"outcome": "blocked", "reason": str(e)}
            except (AuthLocked, AuthRejected) as e:
                return {"outcome": "blocked", "reason": f"Không đăng nhập lại được: {e}"}
            except PortalNotAllowed as e:
                return {"outcome": "blocked", "reason": str(e)}
            except PortalNotSent as e:
                return {"outcome": "blocked", "reason": f"Không lấy được token: {e}"}
            attempt["turn_id"] = turn
            try:
                resp = rt.portal.send("POST", endpoint, params=query, json=body, token=token, purpose="write",
                                      budget_wait=30.0, on_sent=mark_fired)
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
                return {"outcome": "unconfirmed", "reason": f"Đã gửi nhưng không có phản hồi tin được ({e}). Đang đối soát."}
            if resp.status == 401 and not relogged:
                relogged = True
                rt.auth.invalidate(token)
                continue
            message = resp.message
            label, kind = classify_write_response(resp.status, message, json_ok=resp.json_ok)
            base = {"http_status": resp.status, "latency_ms": resp.latency_ms, "response": message[:500],
                    "kind": kind}
            if label == "retry":
                if transient < MAX_TRANSIENT_RETRIES:
                    transient += 1
                    continue
                return {**base, "outcome": "blocked", "reason": f"Portal trả 429 quá {MAX_TRANSIENT_RETRIES} lần."}
            if label == "rejected":
                rt.store.record_evidence("rejection", {"action": action, "class_id": attempt["class_id"],
                                                       "status": resp.status, "body": resp.text[:2000],
                                                       "kind": kind, "attempt_id": attempt["attempt_id"]})
                return {**base, "outcome": "rejected", "reason": message or f"HTTP {resp.status}"}
            if label == "unconfirmed":
                return {**base, "outcome": "unconfirmed",
                        "reason": f"HTTP {resp.status} sau khi gửi: chưa rõ kết quả, đang đối soát. Không gửi lại."}
            if not verify:
                return {**base, "outcome": "sent", "reason": None}
            return {**base, **self._verify(attempt, action, objs)}

    def expected_present(self, action: str, attempt: dict, objs: list[dict]) -> tuple[set[str], set[str]]:
        if action == "regist":
            return {attempt["class_id"]}, set()
        if action == "remove":
            return set(), {attempt["class_id"]}
        old = adapter.class_id_of(objs[0])
        return {attempt["class_id"]}, {old}

    def _verify(self, attempt: dict, action: str, objs: list[dict]) -> dict:
        must, gone = self.expected_present(action, attempt, objs)
        deadline = attempt["fired_at"] + self.readback_window
        after = attempt["fired_at"]
        last_err = None
        while True:
            snap = self.rt.registered_sync.fresh(after)
            if snap.valid and must <= snap.ids and not (gone & snap.ids):
                return {"outcome": "verified", "reason": None}
            if not snap.valid:
                last_err = snap.error
            if time.time() >= deadline:
                break
            after = snap.started_at + 0.001
            time.sleep(0.1)
        why = f"readback lỗi ({last_err})" if last_err else "readback chưa thấy kết quả"
        return {"outcome": "unconfirmed", "reason": f"HTTP 200 nhưng {why}. Đang đối soát; không gửi lại."}


class Reconciler:

    def __init__(self, rt, *, window: float = READBACK_WINDOW):
        self.rt = rt
        self.window = window
        self._absent: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def pending(self) -> list[dict]:
        return [a for a in self.rt.store.attempts(outcome="unconfirmed", limit=1000) if not a["reconciled"]]

    def tick(self) -> list[tuple[dict, str]]:
        if not self._lock.acquire(blocking=False):
            return []
        try:
            done = []
            for a in self.pending():
                verdict = self._check(a)
                if verdict:
                    done.append((a, verdict))
            return done
        finally:
            self._lock.release()

    def _check(self, a: dict) -> str | None:
        rt = self.rt
        ref = a["fired_at"] or a["intent_at"]
        seen = self._absent.setdefault(a["attempt_id"], [])
        after = max(ref + self.window, (seen[-1] + self.window) if seen else 0)
        if time.time() < after:
            snap = rt.registered_sync.last
            if snap is None or not snap.valid or snap.started_at < ref:
                return None
        else:
            snap = rt.registered_sync.fresh(after)
        if not snap.valid:
            return None
        must, gone = self._expect(a)
        if must <= snap.ids and not (gone & snap.ids):
            self._absent.pop(a["attempt_id"], None)
            return "effective"
        if snap.started_at >= after and (not seen or snap.started_at - seen[-1] >= self.window):
            seen.append(snap.started_at)
        if len(seen) >= 2:
            self._absent.pop(a["attempt_id"], None)
            return "ineffective"
        return None

    @staticmethod
    def _expect(a: dict) -> tuple[set[str], set[str]]:
        if a["action"] == "remove":
            return set(), {a["class_id"]}
        return {a["class_id"]}, set()
