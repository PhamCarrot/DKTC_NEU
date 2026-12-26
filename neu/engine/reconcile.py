from __future__ import annotations

import logging
import threading
import time

from neu import evidence
from neu.engine import ApiError
from neu.engine.execute import READBACK_WINDOW
from neu.engine.sync import Snapshot

log = logging.getLogger("neu.execute")


class Reconciler:

    def __init__(self, rt, *, window: float = READBACK_WINDOW):
        self.rt = rt
        self.window = window
        self._absent: dict[str, list[float]] = {}
        self._lock = threading.RLock()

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
        if (a.get("item_id") and rt.locks.busy_item(a["item_id"])) or (
            a.get("course_id") and rt.locks.busy_course(a["course_id"])
        ):
            return None
        if not a.get("program_id"):
            self._absent.pop(a["attempt_id"], None)
            rt.on_unconfirmed_turn_mismatch(a)
            return None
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
        if (snap.context != rt.registered_context() or not att_turn or str(att_turn) != str(snap.turn_id)
                or not rt.attempt_in_context(a, snap.context[1], snap.context[2])):
            self._absent.pop(a["attempt_id"], None)
            rt.on_unconfirmed_turn_mismatch(a, str(snap.turn_id))
            return None
        if a["action"] == "transfer" and not a.get("old_class_id"):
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
        if a["action"] == "transfer" and a.get("old_class_id"):
            return {a["class_id"]}, {a["old_class_id"]}
        return {a["class_id"]}, set()


class ReconcileMixin:
    def _clear_attempt_alert(self, alert_id: str) -> None:
        try:
            self.clear_alert(alert_id)
        except OSError as e:
            log.warning("Không xóa được cảnh báo đối soát: %s", type(e).__name__)

    def reconcile_tick(self, wait: bool = False) -> None:
        with self.lock:
            if self._stopping.is_set():
                return
            t = self._reconcile_thread
            if t is None or not t.is_alive():
                t = threading.Thread(target=self._reconcile_once, name="reconcile", daemon=True)
                self._reconcile_thread = t
                t.start()
        if wait:
            t.join(10)

    def _reconcile_once(self) -> None:
        try:
            with self.reconciler._lock:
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
        evidence.record_settled(self.store, attempt, fields["outcome"], "reconcile")
        self.reservations.release(aid)
        if attempt.get("item_id"):
            self._clear_attempt_alert(f"unconfirmed-turn-{attempt['item_id']}")
        self._clear_attempt_alert(f"unconfirmed-turn-{aid}")
        attempt = {**attempt, **fields}
        self.publish("attempt", self.attempt_view(attempt))
        self.after_reconciled(attempt, verdict)

    def on_unconfirmed_turn_mismatch(self, attempt: dict, current_turn: str | None = None) -> None:
        aid = attempt["attempt_id"]
        att_turn = str(attempt.get("turn_id") or "?")
        if not attempt.get("program_id"):
            title = "Lệnh cũ thiếu chương trình học"
            msg = ("Không biết lệnh này thuộc chương trình học nào. Kiểm tra trên cổng NEU rồi xác nhận kết quả "
                   "của từng lệnh trong Nhật ký gửi.")
        else:
            title = f"Lệnh chưa xác nhận từ đợt {att_turn} không đối soát tự động được"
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
                             title=title, message=msg, item_id=item_id, attempt_id=aid,
                             action_hint="resolve_unconfirmed", dismissible=False)
            self.notifier.notify("unconfirmed_turn_mismatch", title, msg, severity="critical")
        if changed:
            self._emit_plan()

    @staticmethod
    def attempt_in_context(attempt: dict, program_id: str | None, semester_key: str | None) -> bool:
        return bool(program_id and semester_key and attempt.get("program_id") == program_id
                    and attempt.get("semester_key") == semester_key)

    def attempt_turn_active(self, attempt: dict, gate: dict) -> bool:
        return bool(gate["status"] == "open" and attempt.get("turn_id")
                    and str(attempt["turn_id"]) == str(gate["turn_id"])
                    and self.attempt_in_context(attempt, self.program_id(), self.semester_key()))

    def _assert_resolvable(self, attempts: list[dict]) -> None:
        gate = self.gate_state()
        if any(self.attempt_turn_active(a, gate) for a in attempts):
            raise ApiError(409, "turn_still_active", "Đợt của lệnh vẫn mở; bấm Đồng bộ đã ĐK để đối soát.")

    def _resolve_attempt_record(self, attempt: dict, applied: bool) -> dict:
        aid = attempt["attempt_id"]
        fields = {"outcome": "verified" if applied else "rejected", "reconciled": True, "outcome_at": time.time(),
                  "reason": "Người dùng đã kiểm tra trực tiếp và mở khóa lệnh."}
        self.store.update_attempt(aid, **fields)
        evidence.record_settled(self.store, attempt, fields["outcome"], "manual")
        self.reservations.release(aid)
        self._startup_ids.discard(aid)
        self.reconciler._absent.pop(aid, None)
        self._expected_removals.discard(attempt.get("old_class_id"))
        if attempt["action"] == "remove":
            self._expected_removals.discard(attempt["class_id"])
        self._clear_attempt_alert(f"unconfirmed-turn-{aid}")
        view = self.attempt_view({**attempt, **fields})
        view["manually_resolved"] = True
        self.publish("attempt", view)
        return view

    def _registered_snapshot_for_resolution(self) -> Snapshot | None:
        snap = self.registered_sync.last
        if snap and snap.valid and snap.context == self.registered_context() and self.gate_state()["status"] == "open":
            return snap
        return None

    def _finish_manual_resolution(self, it: dict, resolution: str, reg: set[str]) -> None:
        held = next((o["class_id"] for o in it["options"] if o["class_id"] in reg), None)
        if held:
            self._mark_held(it, held)
        else:
            self.store.update_item(it["id"], state=resolution, held_class_id=None, held_rank=None,
                                   stop_reason=None if resolution == "waiting" else
                                   "Đã mở khóa thủ công; kiểm tra lớp trên portal rồi bấm Tiếp tục canh nếu muốn.")
        self._clear_attempt_alert(f"unconfirmed-turn-{it['id']}")

    def resolve_unconfirmed(self, item_id: str, body: dict | None = None) -> dict:
        resolution = (body or {}).get("resolution", "paused")
        if resolution not in ("paused", "waiting"):
            raise ApiError(400, "invalid_body", "resolution phải là 'paused' hoặc 'waiting'.")
        with self.reconciler._lock:
            it = self._get_item(item_id)
            if it["state"] != "unconfirmed":
                raise ApiError(409, "not_unconfirmed", "Chỉ mở khóa được mục đang ở trạng thái Chưa xác nhận.")
            pending = [a for a in self.reconciler.pending() if a.get("item_id") == item_id]
            if any(not a.get("program_id") for a in pending):
                raise ApiError(409, "reconcile_pending", "Lệnh cũ thiếu chương trình học. Kiểm tra trên cổng NEU "
                               "rồi xác nhận kết quả từng lệnh trong Nhật ký gửi.")
            self._assert_resolvable(pending)
            snap = self._registered_snapshot_for_resolution()
            reg = snap.ids if snap else set()
            for a in pending:
                must, gone = self.reconciler._expect(a)
                applied = (snap is not None and self.attempt_in_context(a, snap.context[1], snap.context[2])
                           and must <= reg and not (gone & reg)
                           and (a["action"] != "transfer" or bool(a.get("old_class_id"))))
                self._resolve_attempt_record(a, applied)
            self._finish_manual_resolution(it, resolution, reg)
        self._emit_plan()
        if resolution == "waiting":
            self.decider.kick()
        return {"item": self.item_view(item_id)}

    def resolve_unconfirmed_attempt(self, attempt_id: str, body: dict) -> dict:
        resolution = body.get("resolution")
        if resolution not in ("applied", "not_applied"):
            raise ApiError(400, "invalid_body", "resolution phải là 'applied' hoặc 'not_applied'.")
        with self.reconciler._lock:
            a = self.store.attempt(attempt_id)
            if not a:
                raise ApiError(404, "not_found", "Không tìm thấy lệnh.")
            if a["outcome"] != "unconfirmed" or a["reconciled"]:
                raise ApiError(409, "not_unconfirmed", "Lệnh này không còn chờ xác nhận.")
            self._assert_resolvable([a])
            applied = resolution == "applied"
            view = self._resolve_attempt_record(a, applied)
            item_id = a["item_id"]
            it = self.store.plan_item(item_id) if item_id else None
            if it and not any(p.get("item_id") == item_id for p in self.reconciler.pending()):
                self._finish_manual_resolution(it, "paused", self._resolution_classes(it, a))
            elif item_id and not it:
                self._clear_attempt_alert(f"unconfirmed-turn-{item_id}")
        self._emit_plan()
        return {"attempt": view, "plan_item": self.item_view(item_id) if item_id else None}

    def _resolution_classes(self, item: dict, a: dict) -> set[str]:
        snap = self._registered_snapshot_for_resolution()
        held = item.get("held_class_id")
        registered = {held} if held else set()
        if snap and self.attempt_in_context(a, snap.context[1], snap.context[2]):
            registered = set(snap.ids)
        root = a.get("parent_attempt_id") or a["attempt_id"]
        applied = self.store.query(
            "SELECT * FROM attempts WHERE (attempt_id=? OR parent_attempt_id=?) AND outcome='verified'"
            " ORDER BY intent_at, attempt_id", (root, root))
        for settled in applied:
            must, gone = self.reconciler._expect(settled)
            if settled["action"] == "transfer" and not gone and held and held != settled["class_id"]:
                gone.add(held)
            registered.difference_update(gone)
            registered.update(must)
        return registered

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
        for a in self.reconciler.pending():
            self.store.update_attempt(a["attempt_id"], outcome="unconfirmed")
            self._startup_ids.add(a["attempt_id"])
            if a["action"] in ("regist", "transfer"):
                key = a.get("semester_key") or self.semester_key()
                c = self.store.class_row(key or "", a["class_id"]) or {"class_id": a["class_id"], "course_id": a["course_id"]}
                self.reservations.reserve(a["attempt_id"], course=a.get("course_id") or c.get("course_id") or a["class_id"],
                                          credits=0 if a["action"] == "transfer" else self.class_credits(c, semester_key=key),
                                          slots=c.get("slots") or [], parse_ok=bool(c.get("parse_ok")), item_id=a.get("item_id"))

    def startup_pending(self) -> bool:
        if not self._startup_ids:
            return False
        return any(a["attempt_id"] in self._startup_ids for a in self.reconciler.pending())
