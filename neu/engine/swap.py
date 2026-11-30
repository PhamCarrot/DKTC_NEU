from __future__ import annotations

import logging
import time

from neu import schedule
from neu.store import new_id

log = logging.getLogger("neu.swap")


class SwapRunner:
    def __init__(self, rt):
        self.rt = rt
        self._blocked_notes: dict[tuple, float] = {}

    def locked(self) -> bool:
        return self.rt.portal.destructive_locked

    def _obj(self, class_id: str) -> dict | None:
        rt = self.rt
        if rt.raw.get(class_id):
            return rt.raw[class_id]
        cls = rt.find_class(class_id)
        if cls and cls.get("raw"):
            return cls["raw"]
        for r in rt.store.registered(rt.semester_key()):
            if r["class_id"] == class_id:
                return r.get("raw") or None
        return None

    def _target(self, cls: dict) -> dict:
        return {"class_id": cls["class_id"], "course_id": cls["course_id"], "regist_type": cls["regist_type"]}

    def cross_precheck(self, held: dict, target: dict) -> str | None:
        rt = self.rt
        key = rt.semester_key()
        for action in ("remove", "regist"):
            ok, why = rt.gate.allows(action, key)
            if not ok:
                return f"Cổng chưa cho phép {'hủy' if action == 'remove' else 'đăng ký'}: {why}"
        used = rt.credits_used()
        if used is None:
            return "Chưa biết số tín chỉ đã dùng; không hủy khi không chứng minh được không vượt trần."
        cap = int(rt.setting("credit_cap"))
        after = used - rt.class_credits(held) + rt.class_credits(target)
        if after > cap:
            return f"Vượt trần tín chỉ nếu đổi: {used:g} − {rt.class_credits(held):g} + {rt.class_credits(target):g} = {after:g} > {cap}."
        if not target.get("parse_ok"):
            return f"Lịch của {target['class_id']} không đọc được (bất biến 12)."
        for r in rt.store.registered(key):
            if r["class_id"] == held["class_id"]:
                continue
            if r.get("course_id") == target["course_id"]:
                return f"Đã đăng ký môn {target['course_id']} ở lớp {r['class_id']}."
            if not r.get("parse_ok") or schedule.overlap_weeks(target["slots"], r["slots"]):
                return f"{target['class_id']} trùng (hoặc không kiểm được) với lớp đã đăng ký {r['class_id']}."
        sample = rt.seats.get(target["class_id"])
        if not rt.decider.sample_fresh(sample) or not sample.get("empty") or sample["empty"] <= 0:
            return f"Mẫu ghế của {target['class_id']} không còn mới hoặc đã hết chỗ."
        return None

    def note_blocked(self, item: dict, held: dict, target: dict, reason: str, trigger: str) -> dict | None:
        key = (item["id"] if item else None, held["class_id"], target["class_id"], reason)
        if time.time() - self._blocked_notes.get(key, 0) < 60:
            return None
        self._blocked_notes[key] = time.time()
        att = self.rt._blank_attempt(self._target(held), item, action="remove", trigger=trigger)
        return self.rt.executor._blocked(att, f"Tiền kiểm đổi lớp: {reason} Không hủy.")

    def drop(self, class_id: str, item: dict | None) -> dict:
        rt = self.rt
        cls = rt.find_class(class_id) or {"class_id": class_id, "course_id": None, "regist_type": "KH"}
        obj = self._obj(class_id)
        target = self._target(cls)
        if obj is None:
            return rt.executor._blocked(rt._blank_attempt(target, item, action="remove"),
                                        "Không có đối tượng lớp để gửi lệnh hủy.")
        rt._expected_removals.add(class_id)
        att = rt.executor.run(action="remove", objs=[obj], target=target, item_id=item["id"] if item else None,
                              trigger="manual", courses=[cls["course_id"]] if cls.get("course_id") else [])
        self.after_remove(att, item, manual=True)
        return att

    def after_remove(self, att: dict, item: dict | None, *, manual: bool) -> None:
        rt = self.rt
        cid = att["class_id"]
        if att["outcome"] != "verified":
            if att["outcome"] != "unconfirmed":
                rt._expected_removals.discard(cid)
        if item is None:
            rt._emit_plan()
            return
        it = rt.store.plan_item(item["id"]) or item
        if att["outcome"] == "verified" and manual and it["held_class_id"] == cid:
            rt.store.update_item(it["id"], state="paused", held_class_id=None, held_rank=None,
                                 stop_reason=f"Bạn đã hủy {cid} trong ứng dụng. Bot không tự đăng ký lại; bấm Tiếp tục canh nếu muốn.")
        elif att["outcome"] == "unconfirmed":
            rt.store.update_item(it["id"], state="unconfirmed",
                                 stop_reason="Lệnh hủy chưa rõ kết quả; mục bị khóa tới khi đối soát xong.")
        rt._emit_plan()

    def transfer(self, item: dict | None, held: dict, target: dict, trigger: str) -> dict:
        rt = self.rt
        objs = [self._obj(held["class_id"]), self._obj(target["class_id"])]
        if None in objs:
            return rt.executor._blocked(rt._blank_attempt(self._target(target), item, action="transfer", trigger=trigger),
                                        "Thiếu đối tượng lớp để gửi lệnh chuyển lớp.")
        rt._expected_removals.add(held["class_id"])
        att = rt.executor.run(action="transfer", objs=objs, target=self._target(target),
                              item_id=item["id"] if item else None, trigger=trigger, courses=[target["course_id"]],
                              reservation={"course": target["course_id"], "credits": 0, "slots": target["slots"],
                                           "parse_ok": bool(target["parse_ok"]), "item_id": item["id"] if item else None})
        if att["outcome"] != "verified" and att["outcome"] != "unconfirmed":
            rt._expected_removals.discard(held["class_id"])
        if item:
            it = rt.store.plan_item(item["id"]) or item
            if att["outcome"] == "verified":
                rt._mark_held(it, target["class_id"])
            elif att["outcome"] == "unconfirmed":
                rt.store.update_item(it["id"], state="unconfirmed",
                                     stop_reason="Lệnh chuyển lớp chưa rõ kết quả; mục bị khóa tới khi đối soát xong.")
            elif att["outcome"] == "rejected":
                self._after_target_rejected(it, target, att)
        rt._emit_plan()
        return att

    def _after_target_rejected(self, it: dict, target: dict, att: dict) -> None:
        rt = self.rt
        rank = next((o["rank"] for o in it["options"] if o["class_id"] == target["class_id"]), None)
        if att.get("kind") == "full":
            sample = rt.seats.get(target["class_id"]) or {}
            rt.full_marks[target["class_id"]] = (sample.get("empty"), sample.get("current"))
        elif rank is not None:
            rt.store.update_option(it["id"], rank, stopped_reason=att.get("reason") or "Portal từ chối")

    def cross(self, item: dict | None, held: dict, target: dict, trigger: str) -> list[dict]:
        rt = self.rt
        item_id = item["id"] if item else None
        owner = new_id("chain")
        courses = [held["course_id"], target["course_id"]]
        if not rt.locks.try_acquire(owner, item_id=item_id, courses=courses):
            return [rt.executor._blocked(rt._blank_attempt(self._target(held), item, action="remove", trigger=trigger),
                                         "Đang có lệnh ghi khác cho mục hoặc môn này.")]
        chain: list[dict] = []
        try:
            y_obj, x_obj = self._obj(held["class_id"]), self._obj(target["class_id"])
            if y_obj is None or x_obj is None:
                return [rt.executor._blocked(rt._blank_attempt(self._target(held), item, action="remove", trigger=trigger),
                                             "Thiếu đối tượng lớp để đổi lớp.")]
            rt._expected_removals.add(held["class_id"])
            rm = rt.executor.run(action="remove", objs=[y_obj], target=self._target(held), item_id=item_id,
                                 trigger=trigger, courses=courses, lock_held=True, verify=False)
            chain.append(rm)
            if rm["outcome"] in ("rejected", "blocked"):
                rt._expected_removals.discard(held["class_id"])
                if item:
                    self._after_target_rejected(rt.store.plan_item(item_id), target,
                                                {"kind": "unknown", "reason": f"Hủy {held['class_id']} bị từ chối: {rm.get('reason')}"})
                return chain
            if rm["outcome"] == "unconfirmed":
                self._lock_item(item_id, "Lệnh hủy trong chuỗi đổi lớp chưa rõ kết quả; không gửi đăng ký lớp mới.")
                return chain
            reg = rt.executor.run(action="regist", objs=[x_obj], target=self._target(target), item_id=item_id,
                                  trigger=trigger, courses=courses, parent_attempt_id=rm["attempt_id"], lock_held=True,
                                  reservation={"course": target["course_id"], "credits": rt.class_credits(target),
                                               "slots": target["slots"], "parse_ok": bool(target["parse_ok"]),
                                               "item_id": item_id})
            chain.append(reg)
            self._settle_remove(rm, held)
            if reg["outcome"] == "verified":
                if item:
                    rt._mark_held(rt.store.plan_item(item_id), target["class_id"])
                rt.notifier.notify("swapped", f"Đã đổi {held['class_id']} → {target['class_id']}")
                return chain
            if reg["outcome"] == "unconfirmed":
                self._lock_item(item_id, "Đăng ký lớp mới chưa rõ kết quả; không rollback cho tới khi đối soát khẳng định lớp mới vắng mặt.")
                return chain
            if item and reg["outcome"] == "rejected":
                self._after_target_rejected(rt.store.plan_item(item_id), target, reg)
            chain.extend(self.rollback(item_id, held, rm["attempt_id"], courses, lock_held=True))
            return chain
        finally:
            rt.locks.release(owner)
            rt._emit_plan()

    def _settle_remove(self, rm: dict, held: dict) -> None:
        rt = self.rt
        snap = rt.registered_sync.fresh(time.time())
        if snap.valid and held["class_id"] not in snap.ids:
            fields = {"outcome": "verified", "reason": None}
        else:
            fields = {"outcome": "unconfirmed", "reason": "HTTP 200 nhưng readback cuối chuỗi chưa thấy lớp cũ biến mất. Đang đối soát."}
        fields["outcome_at"] = time.time()
        rt.store.update_attempt(rm["attempt_id"], **fields)
        rm.update(fields)
        rt.publish("attempt", rt.attempt_view(rm))

    def _lock_item(self, item_id: str | None, reason: str) -> None:
        if item_id:
            self.rt.store.update_item(item_id, state="unconfirmed", stop_reason=reason)

    def rollback(self, item_id: str | None, held: dict, root_id: str, courses: list[str], *, lock_held: bool) -> list[dict]:
        rt = self.rt
        y_obj = self._obj(held["class_id"])
        rb = rt.executor.run(action="regist", objs=[y_obj], target=self._target(held), item_id=item_id, trigger="rollback",
                             courses=courses, parent_attempt_id=root_id, lock_held=lock_held,
                             reservation={"course": held["course_id"], "credits": rt.class_credits(held),
                                          "slots": held["slots"], "parse_ok": bool(held["parse_ok"]), "item_id": item_id})
        rt._expected_removals.discard(held["class_id"])
        it = rt.store.plan_item(item_id) if item_id else None
        if rb["outcome"] == "verified":
            if it:
                rt._mark_held(it, held["class_id"])
        elif rb["outcome"] == "unconfirmed":
            self._lock_item(item_id, "Đăng ký lại lớp cũ chưa rõ kết quả; đang đối soát.")
        elif rb["outcome"] == "rejected" and rb.get("kind") == "already":
            rt.registered_sync.read_now()
            self._restore_held(rt.store.plan_item(item_id) if item_id else None)
        else:
            self.lost_seat(item_id, held, rb, root_id)
        return [rb]

    def lost_seat(self, item_id: str | None, held: dict, rb: dict, root_id: str) -> None:
        rt = self.rt
        root = rt.store.attempt(root_id) or {}
        reg = rt.store.query_one("SELECT class_id, reason FROM attempts WHERE parent_attempt_id=? AND trigger!='rollback'"
                                 " ORDER BY intent_at LIMIT 1", (root_id,)) or {}
        msg = (f"Đã hủy {held['class_id']} để lấy {reg.get('class_id')} nhưng lớp mới bị từ chối ({reg.get('reason')})"
               f" và đăng ký lại lớp cũ cũng thất bại ({rb.get('reason')}). Chuỗi: {root.get('attempt_id')}.")
        if item_id:
            rt.store.update_item(item_id, state="lost_seat", held_class_id=None, held_rank=None, stop_reason=msg)
        rt.raise_alert(f"lost-seat-{item_id or held['class_id']}", severity="critical", kind="lost_seat",
                       title="Mất cả 2 lớp khi đổi lớp", message=msg, item_id=item_id, action_hint="resume_or_pick_slot")
        rt.notifier.notify("lost_seat", "Mất cả 2 lớp khi đổi lớp", msg, severity="critical")

    def upgrade_candidate(self, it: dict) -> tuple[dict, dict, str] | None:
        rt = self.rt
        if self.locked() or it["state"] != "held" or it["held_rank"] is None or it["held_rank"] == 0:
            return None
        held = rt.find_class(it["held_class_id"])
        if not held:
            return None
        for o in it["options"]:
            if o["rank"] >= it["held_rank"]:
                break
            if o["stopped_reason"]:
                continue
            same = o["course_id"] == held["course_id"]
            if (same and not it["upgrade_same"]) or (not same and not it["upgrade_cross"]):
                continue
            sample = rt.seats.get(o["class_id"])
            if not rt.decider.sample_fresh(sample) or not sample.get("empty") or sample["empty"] <= 0:
                continue
            mark = rt.full_marks.get(o["class_id"])
            if mark is not None and mark == (sample.get("empty"), sample.get("current")):
                continue
            target = rt.find_class(o["class_id"], o["regist_type"])
            if target:
                return held, target, "same" if same else "cross"
        return None

    def run_upgrade(self, it: dict, held: dict, target: dict, kind: str) -> None:
        rt = self.rt
        if self.locked():
            return
        if kind == "same":
            ok, why = rt.gate.allows("transfer", rt.semester_key())
            if not ok:
                return
            self.transfer(it, held, target, "upgrade")
            return
        reason = self.cross_precheck(held, target)
        if reason:
            self.note_blocked(it, held, target, reason, "upgrade")
            return
        self.cross(it, held, target, "upgrade")

    def after_reconciled(self, attempt: dict, verdict: str, item: dict | None) -> bool:
        rt = self.rt
        item_id = item["id"] if item else None
        trig, action = attempt.get("trigger"), attempt["action"]
        if action == "remove" and trig == "manual":
            if verdict == "effective":
                self.after_remove({**attempt, "outcome": "verified"}, item, manual=True)
            else:
                rt._expected_removals.discard(attempt["class_id"])
                self._restore_held(item)
            return True
        if action == "remove" and trig == "upgrade":
            if verdict == "effective":
                self._after_remove_effective(attempt, item)
            else:
                rt._expected_removals.discard(attempt["class_id"])
                if not self._pending_chain(attempt):
                    self._restore_held(item)
            return True
        if action == "transfer":
            if verdict == "effective" and item:
                rt._mark_held(item, attempt["class_id"])
            else:
                self._restore_held(item)
            return True
        if action == "regist" and trig == "upgrade" and attempt.get("parent_attempt_id"):
            if verdict == "effective":
                if item:
                    rt._mark_held(item, attempt["class_id"])
                return True
            root = rt.store.attempt(attempt["parent_attempt_id"]) or {}
            if root.get("outcome") == "unconfirmed" and not root.get("reconciled"):
                return True
            held = rt.find_class(root.get("class_id") or "")
            if held and held["class_id"] in rt.registered_ids():
                self._restore_held(item)
            elif held:
                self.rollback(item_id, held, root["attempt_id"], [held["course_id"], attempt.get("course_id")], lock_held=False)
            return True
        if action == "regist" and trig == "rollback":
            held = rt.find_class(attempt["class_id"])
            if verdict == "effective" and item:
                rt._mark_held(item, attempt["class_id"])
            elif held:
                self.lost_seat(item_id, held, {**attempt, "reason": "đối soát: lớp cũ không còn"},
                               attempt.get("parent_attempt_id"))
            return True
        return False

    def _pending_chain(self, attempt: dict) -> bool:
        root = attempt.get("parent_attempt_id") or attempt["attempt_id"]
        for a in self.rt.store.attempts(outcome="unconfirmed", limit=1000):
            if a["reconciled"] or a["attempt_id"] == attempt["attempt_id"]:
                continue
            if a["attempt_id"] == root or a.get("parent_attempt_id") == root:
                return True
        return False

    def _after_remove_effective(self, rm: dict, item: dict | None) -> None:
        rt = self.rt
        if self._pending_chain(rm):
            return
        children = rt.store.query(
            "SELECT course_id, action, trigger, outcome FROM attempts WHERE parent_attempt_id=?", (rm["attempt_id"],))
        failed = next((c for c in children if c["action"] == "regist" and c["trigger"] != "rollback"
                       and c["outcome"] == "rejected"), None)
        rolled_back = any(c["trigger"] == "rollback" for c in children)
        held = rt.find_class(rm["class_id"])
        if failed and not rolled_back and held and rm["class_id"] not in rt.registered_ids():
            self.rollback(item["id"] if item else None, held, rm["attempt_id"],
                          [held["course_id"], failed["course_id"]], lock_held=False)
            return
        self._restore_held(item)

    def _restore_held(self, item: dict | None) -> None:
        rt = self.rt
        if not item:
            return
        reg = rt.registered_ids()
        held = next((o for o in item["options"] if o["class_id"] in reg), None)
        if held:
            rt._mark_held(item, held["class_id"])
        else:
            rt.store.update_item(item["id"], state="waiting", held_class_id=None, held_rank=None, stop_reason=None)
