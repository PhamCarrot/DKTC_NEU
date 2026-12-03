from __future__ import annotations

from neu import adapter, schedule
from neu.store import new_id


class SwapReconciliation:
    def _mark_swap_destination(self, item: dict, class_id: str) -> None:
        rt = self.rt
        if any(o["class_id"] == class_id for o in item["options"]):
            rt._mark_held(item, class_id)
        else:
            rt.store.update_item(item["id"], state="paused", held_class_id=None, held_rank=None,
                                 stop_reason="Đã đổi sang lớp nằm ngoài mục; mục được tạm dừng.")

    def rollback(self, item_id: str | None, held: dict, root_id: str, courses: list[str], *, lock_held: bool) -> list[dict]:
        rt = self.rt
        session, root = rt.session, rt.store.attempt(root_id)
        context = (root["turn_id"], root["program_id"], root["semester_key"])
        item = rt.store.plan_item(item_id) if item_id else None
        attempt_id = new_id("att")
        attempted = None

        def authorize():
            self._check_context(session, context)

        def block(reason):
            a = rt._blank_attempt(self._target(held), item, trigger="rollback")
            return rt.executor._blocked({**a, "parent_attempt_id": root_id}, reason)

        try:
            authorize()
            y_cls_obj = self._class_obj(held["class_id"], held.get("course_id"), held.get("regist_type"))
            if y_cls_obj is None:
                attempted = block("Thiếu đối tượng lớp để đăng ký lại lớp cũ.")
            elif adapter.is_parent_or_child(y_cls_obj):
                attempted = block("Lớp có lớp con thực hành/bài tập; không đăng ký lại.")
            else:
                cr = root.get("rollback_credits")
                if cr is None:
                    cr = rt.class_credits(held)
                slots, parse_ok = held.get("slots") or [], bool(held.get("parse_ok"))
                if adapter.F_SCHEDULES in y_cls_obj:
                    slots, parse_ok = schedule.parse(y_cls_obj[adapter.F_SCHEDULES])
                used = rt.credits_used()
                cap, _ = rt.effective_credit_cap(used=used)
                reason = rt.reservations.try_reserve(attempt_id, course=held["course_id"], credits=cr,
                                                     slots=slots, parse_ok=parse_ok, used=used, cap=cap, item_id=item_id)
                if reason:
                    attempted = block(f"Sổ giữ chỗ chặn đăng ký lại: {reason}.")
                else:
                    attempted = rt.executor.run(action="regist", objs=[y_cls_obj], target=self._target(held),
                                                item_id=item_id, trigger="rollback", courses=courses, parent_attempt_id=root_id,
                                                authorize=authorize, lock_held=lock_held, attempt_id=attempt_id)
        except rt.Blocked as e:
            attempted = block(str(e))
        finally:
            if not attempted or attempted["outcome"] != "unconfirmed":
                rt.reservations.release(attempt_id)
        rt._expected_removals.discard(held["class_id"])
        if attempted["outcome"] == "verified":
            if item:
                rt._mark_held(item, held["class_id"])
        elif attempted["outcome"] == "rejected" and attempted.get("kind") == "already":
            snapshot = rt.registered_sync.read_now()
            if snapshot.valid and snapshot.context == context and held["class_id"] in snapshot.ids:
                self._restore_held(item)
            else:
                self.lost_seat(item_id, held, attempted, root_id)
        elif attempted["outcome"] != "unconfirmed":
            if attempted.get("kind") == "full":
                rt.mark_class_full(held["class_id"], attempted.get("seat_sample"))
            self.lost_seat(item_id, held, attempted, root_id)
        return [attempted]

    def lost_seat(self, item_id: str | None, held: dict, rb: dict, root_id: str) -> None:
        rt = self.rt
        root = rt.store.attempt(root_id) or {}
        reg = rt.store.query_one("SELECT class_id, reason FROM attempts WHERE parent_attempt_id=? AND trigger!='rollback'"
                                 " ORDER BY intent_at LIMIT 1", (root_id,)) or {}
        target = reg.get("class_id") or root.get("swap_target_class_id") or "lớp mới"
        msg = (f"Đã hủy {held['class_id']} để lấy {target} và chưa giữ được lớp nào."
               f" Đăng ký lại lớp cũ không thành công ({rb.get('reason')}). Mục quay về chờ để canh lựa chọn khác.")
        if item_id:
            rt.store.update_item(item_id, state="waiting", held_class_id=None, held_rank=None, stop_reason=msg)
        rt.raise_alert(f"lost-seat-{item_id or held['class_id']}", severity="critical", kind="lost_seat",
                       title="Mất cả 2 lớp khi đổi lớp", message=msg, item_id=item_id, action_hint="resume_or_pick_slot")
        rt.notifier.notify("lost_seat", "Mất cả 2 lớp khi đổi lớp", msg, severity="critical")
        rt.decider.kick()

    def after_reconciled(self, attempt: dict, verdict: str, item: dict | None) -> bool:
        rt = self.rt
        item_id = item["id"] if item else None
        aid = attempt["attempt_id"]
        trig, action = attempt.get("trigger"), attempt["action"]
        if action == "remove":
            rt._expected_removals.discard(attempt["class_id"])
            children = rt.store.query("SELECT * FROM attempts WHERE parent_attempt_id=?", (aid,))
            if self._pending_chain(attempt):
                return True
            if children or attempt.get("swap_target_class_id") or trig == "upgrade":
                if verdict == "effective":
                    self._after_remove_effective(attempt, item, children)
                else:
                    self._restore_held(item)
            elif verdict == "effective":
                self.after_remove(attempt, item, manual=True)
            else:
                self._restore_held(item)
            return True
        if action == "transfer":
            rt._expected_removals.discard(attempt.get("old_class_id"))
            if not self._pending_chain(attempt):
                if verdict == "effective" and item:
                    self._mark_swap_destination(item, attempt["class_id"])
                else:
                    self._restore_held(item)
            return True
        root_id = attempt.get("parent_attempt_id")
        if action == "regist" and root_id:
            if self._pending_chain(attempt):
                return True
            if trig == "rollback":
                if verdict == "effective" and item:
                    rt._mark_held(item, attempt["class_id"])
                elif verdict != "effective":
                    self.lost_seat(item_id, attempt, {**attempt, "reason": "đối soát: lớp cũ không còn"}, root_id)
            elif verdict == "effective":
                if item:
                    self._mark_swap_destination(item, attempt["class_id"])
            else:
                root = rt.store.attempt(root_id)
                if root and root["outcome"] == "verified":
                    self._recover_old_section(root, item, attempt.get("course_id"))
                else:
                    self._restore_held(item)
            return True
        return False

    def _pending_chain(self, attempt: dict) -> bool:
        root = attempt.get("parent_attempt_id") or attempt["attempt_id"]
        return any(a["attempt_id"] != attempt["attempt_id"] and
                   (a["attempt_id"] == root or a.get("parent_attempt_id") == root)
                   for a in self.rt.reconciler.pending())

    def _after_remove_effective(self, rm: dict, item: dict | None, children: list[dict]) -> None:
        forward = next((c for c in children if c["action"] == "regist" and c["trigger"] != "rollback"), None)
        if forward and forward["outcome"] == "verified":
            if item:
                self._mark_swap_destination(item, forward["class_id"])
        elif not any(c["trigger"] == "rollback" for c in children):
            self._recover_old_section(rm, item, forward.get("course_id") if forward else None)
        else:
            self._restore_held(item)

    def _recover_old_section(self, root: dict, item: dict | None, target_course: str | None) -> None:
        rt = self.rt
        cid = root["class_id"]
        if cid in rt.registered_ids():
            self._restore_held(item)
            return
        held = rt.find_class(cid, root.get("regist_type")) or rt.find_class(cid, "") or root
        self.rollback(item["id"] if item else None, held, root["attempt_id"],
                      [c for c in (held.get("course_id"), target_course) if c], lock_held=False)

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
