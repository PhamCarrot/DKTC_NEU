from __future__ import annotations

import logging
import threading
import time

from neu.auth import AuthLocked, AuthRejected
from neu.engine import ApiError, _num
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
            verify: bool = True, old_class_id: str | None = None) -> dict:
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
            outcome = self._send(attempt, action, objs, authorize, verify, old_class_id=old_class_id)
        except Exception as e:
            log.exception("lệnh ghi lỗi bất ngờ")
            outcome = {"outcome": "unconfirmed" if attempt.get("fired_at") else "blocked",
                       "reason": f"lỗi nội bộ: {type(e).__name__}"}
        finally:
            if not lock_held:
                rt.locks.release(attempt_id)
        attempt.update(outcome)
        attempt["outcome_at"] = time.time() if attempt["outcome"] != "sent" else None
        row = {k: attempt[k] for k in ("turn_id", "fired_at", "outcome", "outcome_at", "reason", "http_status",
                                       "latency_ms", "response") if k in attempt}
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

    def _send(self, attempt: dict, action: str, objs: list[dict], authorize, verify: bool = True,
              old_class_id: str | None = None) -> dict:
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

            def check_ready() -> None:
                ok_now, why_now = rt.gate.allows(action, rt.semester_key())
                if not ok_now:
                    raise Blocked(f"Cổng chưa cho phép lệnh ghi: {why_now}")
                if rt.gate.turn_id() != turn:
                    raise Blocked("Đợt đăng ký vừa đổi trong lúc chờ lượt gửi.")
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
        while True:
            snap = self.rt.registered_sync.fresh(after)
            att_turn = attempt.get("turn_id")
            if snap.valid and att_turn and snap.turn_id and str(att_turn) != str(snap.turn_id):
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
        att_turn = a.get("turn_id")
        if att_turn and snap.turn_id and str(att_turn) != str(snap.turn_id):
            self._absent.pop(a["attempt_id"], None)
            rt.on_unconfirmed_turn_mismatch(a, str(snap.turn_id))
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


class ReconcileMixin:
    def reconcile_tick(self, wait: bool = False) -> None:
        t = self._reconcile_thread
        if t is not None and t.is_alive():
            if wait:
                t.join(10)
            return
        t = threading.Thread(target=self._reconcile_once, name="reconcile", daemon=True)
        self._reconcile_thread = t
        t.start()
        if wait:
            t.join(10)

    def _reconcile_once(self) -> None:
        try:
            for attempt, verdict in self.reconciler.tick():
                self.on_reconciled(attempt, verdict)
        except Exception:
            log.exception("đối soát lỗi")

    def on_reconciled(self, attempt: dict, verdict: str) -> None:
        aid = attempt["attempt_id"]
        if verdict == "effective":
            fields = {"outcome": "verified", "reconciled": True, "outcome_at": time.time(),
                      "reason": "Đối soát: readback thấy kết quả của lệnh."}
        else:
            fields = {"outcome": "rejected", "reconciled": True, "outcome_at": time.time(),
                      "reason": "Đối soát: hai lần readback hợp lệ, cách nhau một cửa sổ chờ, đều cho thấy lệnh không có hiệu lực."}
        self.store.update_attempt(aid, **fields)
        self.reservations.release(aid)
        if attempt.get("item_id"):
            self.clear_alert(f"unconfirmed-turn-{attempt['item_id']}")
        self.clear_alert(f"unconfirmed-turn-{aid}")
        attempt = {**attempt, **fields}
        self.publish("attempt", self.attempt_view(attempt))
        self.after_reconciled(attempt, verdict)

    def on_unconfirmed_turn_mismatch(self, attempt: dict, current_turn: str) -> None:
        aid = attempt["attempt_id"]
        att_turn = str(attempt.get("turn_id") or "?")
        msg = (f"Lệnh từ đợt {att_turn} chưa đối soát được vì portal đang ở đợt {current_turn}."
               " Kiểm tra trực tiếp trên tinchi.neu.edu.vn rồi mở khóa mục.")
        item_id = attempt.get("item_id")
        changed = False
        if item_id:
            it = self.store.plan_item(item_id)
            if it and it["state"] == "unconfirmed" and it.get("stop_reason") != msg:
                self.store.update_item(item_id, stop_reason=msg)
                changed = True
        alert_id = f"unconfirmed-turn-{item_id or aid}"
        if not any(a["id"] == alert_id for a in self.alerts()):
            self.raise_alert(alert_id, severity="critical", kind="unconfirmed_turn_mismatch",
                             title=f"Lệnh chưa xác nhận từ đợt {att_turn} không đối soát tự động được",
                             message=msg, item_id=item_id, action_hint="resolve_unconfirmed", dismissible=False)
            self.notifier.notify("unconfirmed_turn_mismatch",
                                 f"Cần kiểm tay lệnh đợt {att_turn}", msg, severity="critical")
        if changed:
            self._emit_plan()

    def resolve_unconfirmed(self, item_id: str, body: dict | None = None) -> dict:
        it = self._get_item(item_id)
        if it["state"] != "unconfirmed":
            raise ApiError(409, "not_unconfirmed", "Chỉ mở khóa được mục đang ở trạng thái Chưa xác nhận.")
        resolution = str((body or {}).get("resolution") or "paused").strip()
        if resolution not in ("paused", "waiting"):
            raise ApiError(400, "invalid_body", "resolution phải là 'paused' hoặc 'waiting'.")
        pending = [a for a in self.reconciler.pending() if a.get("item_id") == item_id]
        gate = self.gate_state()
        cur_turn = gate.get("turn_id")
        if gate.get("status") == "open" and cur_turn:
            for a in pending:
                if a.get("turn_id") and str(a["turn_id"]) == str(cur_turn):
                    raise ApiError(409, "turn_still_active",
                                   f"Đợt {cur_turn} vẫn đang mở; bấm Đồng bộ đã ĐK để đối soát thay vì bỏ qua.")
        now = time.time()
        reg = self.registered_ids()
        held_opt = next((o for o in it["options"] if o["class_id"] in reg), None)
        reason = f"Người dùng xác nhận mở khóa thủ công sau khi kiểm tra portal (chuyển {resolution})."
        for a in pending:
            aid = a["attempt_id"]
            out = "verified" if (held_opt and a["action"] == "regist" and held_opt["class_id"] == a["class_id"]) else "rejected"
            self.store.update_attempt(aid, outcome=out, reconciled=True, outcome_at=now, reason=reason)
            self.reservations.release(aid)
            self._startup_ids.discard(aid)
            self.publish("attempt", self.attempt_view(self.store.attempt(aid)))
            self.clear_alert(f"unconfirmed-turn-{aid}")
        self.clear_alert(f"unconfirmed-turn-{item_id}")
        if held_opt:
            self._mark_held(it, held_opt["class_id"])
        elif resolution == "waiting":
            self.store.update_item(item_id, state="waiting", held_class_id=None, held_rank=None, stop_reason=None)
        else:
            self.store.update_item(item_id, state="paused", held_class_id=None, held_rank=None,
                                   stop_reason="Đã mở khóa thủ công; kiểm tra lớp trên portal rồi bấm Tiếp tục canh nếu muốn.")
        self._emit_plan()
        if resolution == "waiting":
            self.decider.kick()
        return {"item": self.item_view(item_id)}

    def after_reconciled(self, attempt: dict, verdict: str) -> None:
        self._startup_ids.discard(attempt["attempt_id"])
        item_id = attempt.get("item_id")
        it = self.store.plan_item(item_id) if item_id else None
        if self.swaps.after_reconciled(attempt, verdict, it):
            self._emit_plan()
            self.decider.kick()
            return
        if not it:
            self.decider.kick()
            return
        if attempt["action"] == "regist" and verdict == "effective":
            self._mark_held(it, attempt["class_id"])
        elif (attempt["action"] == "regist" and it["state"] == "unconfirmed"
              and self.ineffective_count(item_id, attempt["class_id"]) >= 2):
            self.store.update_item(item_id, state="stopped",
                                   stop_reason=f"Đã gửi lại {attempt['class_id']} một lần sau đối soát mà vẫn không có hiệu lực."
                                               " Kiểm tra trên portal rồi bấm Tiếp tục canh.")
        elif it["state"] == "unconfirmed":
            reg = self.registered_ids()
            held = it["held_class_id"] if it["held_class_id"] in reg else None
            rank = next((o["rank"] for o in it["options"] if o["class_id"] == held), None)
            self.store.update_item(item_id, state="waiting" if held is None else ("done" if rank == 0 else "held"),
                                   held_class_id=held, held_rank=rank, stop_reason=None)
        self._emit_plan()
        self.decider.kick()

    def _mark_held(self, it: dict, class_id: str) -> None:
        rank = next((o["rank"] for o in it["options"] if o["class_id"] == class_id), None)
        if rank is None:
            return
        self.store.update_item(it["id"], held_class_id=class_id, held_rank=rank,
                               state="done" if rank == 0 else "held", stop_reason=None)

    def _item_of(self, class_id: str, item_id: str | None = None) -> tuple[dict | None, int | None]:
        for it in self._active_items():
            if item_id and it["id"] != item_id:
                continue
            for o in it["options"]:
                if o["class_id"] == class_id:
                    return it, o["rank"]
        return None, None

    def _recover_intents(self) -> None:
        for a in self.store.attempts(open_only=True, limit=1000):
            self.store.update_attempt(a["attempt_id"], outcome="unconfirmed", outcome_at=time.time(),
                                      reason="Tiến trình dừng giữa chừng sau khi ghi intent: lệnh có thể đã rời máy."
                                             " Đối soát trước mọi lệnh ghi.")
            if a.get("item_id") and self.store.plan_item(a["item_id"]):
                self.store.update_item(a["item_id"], state="unconfirmed",
                                       stop_reason="Có lệnh ghi chưa rõ kết quả từ lần chạy trước; mục bị khóa tới khi đối soát xong.")
        for a in self.reconciler.pending():
            self._startup_ids.add(a["attempt_id"])
            if a["action"] == "regist":
                c = self.store.class_row(a.get("semester_key") or self.semester_key() or "", a["class_id"]) or {}
                self.reservations.reserve(a["attempt_id"], course=a.get("course_id") or c.get("course_id") or a["class_id"],
                                          credits=_num(c.get("credits")), slots=c.get("slots") or [],
                                          parse_ok=bool(c.get("parse_ok")), item_id=a.get("item_id"))

    def startup_pending(self) -> bool:
        if not self._startup_ids:
            return False
        open_ids = {a["attempt_id"] for a in self.reconciler.pending()}
        self._startup_ids &= open_ids
        return bool(self._startup_ids)
