from __future__ import annotations

import logging
import time

from neu import adapter, evidence, schedule
from neu.engine.budget import PRIO_READBACK
from neu.engine.swap_reconcile import SwapReconciliation
from neu.store import new_id

log = logging.getLogger("neu.swap")


class SwapRunner(SwapReconciliation):
    def __init__(self, rt):
        self.rt = rt
        self._blocked_notes: dict[tuple, float] = {}

    def locked(self) -> bool:
        return self.rt.portal.destructive_auto_locked or self.rt.portal.read_only

    def _remove_obj(self, class_id: str) -> dict | None:
        rt = self.rt
        key = rt.semester_key()
        if not key:
            return None
        for r in rt.store.registered(key):
            if r["class_id"] == class_id:
                return r.get("raw") or None
        return None

    def _class_obj(self, class_id: str, course_id: str | None = None, regist_type: str | None = None) -> dict | None:
        rt = self.rt
        if rt.raw.get(class_id):
            return rt.raw[class_id]
        cls = rt.find_class(class_id, regist_type)
        if cls and cls.get("raw"):
            return cls["raw"]
        context = rt.read_context()
        session, program, key, _generation = context
        if course_id and session and program and key:
            rtype = regist_type or ""
            rows, _ = rt.fetch_course_classes(session, program, rtype or adapter.DEFAULT_REGIST_TYPE,
                                              course_id, priority=PRIO_READBACK, store_regist_type=rtype)
            with rt.lock:
                if rows is not None and context == rt.read_context():
                    rt.store.upsert_classes(key, rows)
                    for row in rows:
                        rt.raw.setdefault(row["class_id"], row["raw"])
                    return next((row["raw"] for row in rows if row["class_id"] == class_id), None)
        return None

    def _target(self, cls: dict) -> dict:
        return {"class_id": cls["class_id"], "course_id": cls.get("course_id"),
                "regist_type": cls.get("regist_type") or adapter.DEFAULT_REGIST_TYPE}

    def cross_precheck(self, held: dict, target: dict, *, reservation_id: str | None = None,
                       removing: bool = True) -> str | None:
        rt = self.rt
        key = rt.semester_key()
        rm_obj = self._remove_obj(held["class_id"])
        cls_obj = rt.raw.get(target["class_id"]) or target.get("raw")
        if reservation_id is None and not cls_obj:
            cls_obj = self._class_obj(target["class_id"], target.get("course_id"), target.get("regist_type"))
        if (adapter.is_parent_or_child(rm_obj) or adapter.is_parent_or_child(held.get("raw"))
                or adapter.is_parent_or_child(cls_obj) or adapter.is_parent_or_child(target.get("raw"))):
            return "Lớp có lớp con thực hành/bài tập; không gửi hủy hoặc đổi lớp."
        if removing and not adapter.row_allows(rm_obj, adapter.F_ROW_DELETE):
            return f"Dòng {held['class_id']} không còn cho phép hủy (IsDelete=false hoặc thiếu dòng)."
        for action in (("remove", "regist") if removing else ("regist",)):
            ok, why = rt.gate.allows(action, key, target.get("regist_type") or "")
            if not ok:
                return f"Cổng chưa cho phép {'hủy' if action == 'remove' else 'đăng ký'}: {why}"
        used = rt.credits_used()
        held_cr = rt.class_credits(rt.resolve_registered_class(held["class_id"]) or held) if rm_obj is not None else 0
        target_cr = rt.class_credits(target)
        if used is None or held_cr is None or target_cr is None:
            return "Chưa rõ số tín chỉ của lớp hoặc đã dùng; không hủy khi không chứng minh được không vượt trần."
        cap, _ = rt.effective_credit_cap(used=used)
        after = used - held_cr + target_cr
        if after > cap:
            return f"Vượt trần tín chỉ nếu đổi: {used:g} − {held_cr:g} + {target_cr:g} = {after:g} > {cap}."
        if reservation_id is not None:
            reason = rt.reservations.check(course=target["course_id"], credits=target_cr, slots=target["slots"],
                                            parse_ok=bool(target["parse_ok"]), used=used - held_cr, cap=cap,
                                            ignore=reservation_id)
            if reason:
                return f"Sổ giữ chỗ chặn: {reason}."
        if not target.get("parse_ok"):
            return f"Lịch của {target['class_id']} không đọc được (bất biến 12)."
        target_empty = bool(target.get("parse_ok")) and not (target.get("slots") or [])
        for r in rt.store.registered(key):
            if r["class_id"] == held["class_id"]:
                continue
            if r.get("course_id") == target.get("course_id"):
                return f"Đã đăng ký môn {target['course_id']} ở lớp {r['class_id']}."
            if target_empty or (r.get("parse_ok") and not (r.get("slots") or [])):
                continue
            if not r.get("parse_ok") or schedule.overlap_weeks(target["slots"], r["slots"]):
                return f"{target['class_id']} trùng (hoặc không kiểm được) với lớp đã đăng ký {r['class_id']}."
        return self._upgrade_seat_reason(target["class_id"])

    def _upgrade_seat_reason(self, class_id: str) -> str | None:
        rt = self.rt
        sample = rt.seats.get(class_id)
        if (not rt.decider.sample_fresh(sample) or not sample.get("empty") or sample["empty"] <= 0
                or rt.full_marks.get(class_id) == (sample.get("empty"), sample.get("current"))):
            return f"Mẫu ghế của {class_id} không còn mới hoặc đã hết chỗ."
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
        session, context = rt.session, rt.registered_context()
        cls = rt.resolve_registered_class(class_id) or {"class_id": class_id, "course_id": None, "regist_type": None}
        obj = self._remove_obj(class_id)
        target = self._target(cls)
        if obj is None:
            return rt.executor._blocked(rt._blank_attempt(target, item, action="remove"),
                                        "Không có đối tượng lớp từ Rows để gửi lệnh hủy.")
        if adapter.is_parent_or_child(obj) or adapter.is_parent_or_child(cls.get("raw")):
            return rt.executor._blocked(rt._blank_attempt(target, item, action="remove"),
                                        "Lớp có lớp con thực hành/bài tập; không gửi lệnh hủy.")
        if not adapter.row_allows(obj, adapter.F_ROW_DELETE):
            return rt.executor._blocked(rt._blank_attempt(target, item, action="remove"),
                                        f"Dòng {class_id} trên portal tắt quyền hủy (IsDelete=false).")
        owner = new_id("att")
        item_id = item["id"] if item else None
        courses = [cls["course_id"]] if cls.get("course_id") else []
        if not rt.locks.try_acquire(owner, item_id=item_id, courses=courses):
            return rt.executor._blocked(rt._blank_attempt(target, item, action="remove"),
                                        "Đang có lệnh ghi khác cho mục hoặc môn này.")

        def authorize():
            self._check_context(session, context)
            current = self._remove_obj(class_id)
            if not adapter.row_allows(current, adapter.F_ROW_DELETE) or adapter.is_parent_or_child(current):
                raise rt.Blocked("Dòng đã đăng ký không còn cho phép hủy.")

        att = None
        try:
            rt._expected_removals.add(class_id)
            att = rt.executor.run(action="remove", objs=[obj], target=target, item_id=item_id, trigger="manual",
                                  courses=courses, authorize=authorize, attempt_id=owner, lock_held=True)
            self.after_remove(att, item, manual=True)
            return att
        finally:
            if att is None:
                rt._expected_removals.discard(class_id)
            rt.locks.release(owner)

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
        rt._emit_plan()

    def transfer(self, item: dict | None, held: dict, target: dict, trigger: str, *, authorize=None,
                 acknowledge_warnings: bool = False) -> dict:
        rt = self.rt
        owner = new_id("att")
        item_id = item["id"] if item else None
        session, context = rt.session, rt.registered_context()
        if not rt.locks.try_acquire(owner, item_id=item_id, courses=[target["course_id"]]):
            return rt.executor._blocked(rt._blank_attempt(self._target(target), item, action="transfer", trigger=trigger),
                                        "Đang có lệnh ghi khác cho mục hoặc môn này.")

        def check_ready():
            with rt.lock:
                self._check_context(session, context)
                if authorize:
                    authorize()
                row = self._remove_obj(held["class_id"])
                if not adapter.row_allows(row, adapter.F_ROW_TRANSFER) or adapter.is_parent_or_child(row):
                    raise rt.Blocked("Dòng đã đăng ký không còn cho phép chuyển nhóm (IsTranfer=false hoặc thiếu dòng).")
                current = self._upgrade_target(target) if trigger == "upgrade" else (
                    rt.find_class(target["class_id"], target.get("regist_type")) or target)
                if trigger != "manual" or not acknowledge_warnings:
                    reason = self._transfer_schedule_reason(held, current)
                    if reason:
                        raise rt.Blocked(reason)
                if trigger == "upgrade":
                    reason = self._upgrade_seat_reason(current["class_id"])
                    if reason:
                        raise rt.Blocked(reason)
                    used = rt.credits_used()
                    cap, _ = rt.effective_credit_cap(used=used)
                    reason = rt.reservations.check(course=current["course_id"], credits=0, slots=current["slots"],
                                                    parse_ok=bool(current["parse_ok"]), used=used, cap=cap, ignore=owner)
                    if reason:
                        raise rt.Blocked(f"Sổ giữ chỗ chặn: {reason}.")

        att = None
        try:
            att = self._transfer(item, held, target, trigger, owner, check_ready, context, acknowledge_warnings)
            return att
        finally:
            if not att or att["outcome"] != "unconfirmed":
                rt.reservations.release(owner)
            rt.locks.release(owner)

    def _transfer(self, item: dict | None, held: dict, target: dict, trigger: str,
                  owner: str, authorize, context: tuple, acknowledge_warnings: bool) -> dict:
        rt = self.rt
        tgt = self._target(target)
        rm_row = self._remove_obj(held["class_id"])
        cls_obj = self._class_obj(target["class_id"], target.get("course_id"), target.get("regist_type"))
        if (adapter.is_parent_or_child(rm_row) or adapter.is_parent_or_child(held.get("raw"))
                or adapter.is_parent_or_child(cls_obj) or adapter.is_parent_or_child(target.get("raw"))):
            return rt.executor._blocked(rt._blank_attempt(tgt, item, action="transfer", trigger=trigger),
                                        "Lớp có lớp con thực hành/bài tập; không gửi lệnh chuyển nhóm.")
        if not adapter.row_allows(rm_row, adapter.F_ROW_TRANSFER):
            return rt.executor._blocked(rt._blank_attempt(tgt, item, action="transfer", trigger=trigger),
                                        f"Dòng {held['class_id']} trên portal tắt quyền chuyển nhóm (IsTranfer=false).")
        if cls_obj is None:
            return rt.executor._blocked(rt._blank_attempt(tgt, item, action="transfer", trigger=trigger),
                                        "Thiếu đối tượng lớp đích để gửi lệnh chuyển nhóm.")
        if (trigger != "manual" or not acknowledge_warnings) and (reason := self._transfer_schedule_reason(held, target)):
            msg = f"{reason} Chưa gửi; xác nhận cảnh báo để tiếp tục." if trigger == "manual" else reason
            return rt.executor._blocked(rt._blank_attempt(tgt, item, action="transfer", trigger=trigger), msg)
        seat_sample = rt.seat_signature(target["class_id"])
        turn, program, _semester = context
        try:
            chk = rt.session.read("POST", adapter.EP_CHECK_EXITS_CHANGE,
                                  params={"TurnID": str(turn), "StudyProgramID": str(program)},
                                  json=[cls_obj], priority=PRIO_READBACK)
        except Exception as e:
            return rt.executor._blocked(rt._blank_attempt(tgt, item, action="transfer", trigger=trigger),
                                        f"Không kiểm tra được chuyển nhóm: {type(e).__name__}")
        if chk.status != 200 or not chk.json_ok or not isinstance(chk.data, dict):
            return rt.executor._blocked(rt._blank_attempt(tgt, item, action="transfer", trigger=trigger),
                                        f"Kiểm tra chuyển nhóm trả lỗi HTTP {chk.status}.")
        if chk.data.get(adapter.F_CHK_FULL):
            rt.mark_class_full(target["class_id"], seat_sample)
            return rt.executor._blocked(rt._blank_attempt(tgt, item, action="transfer", trigger=trigger),
                                        "Lớp học phần đích đã đủ số lượng.")
        used = rt.credits_used()
        cap, _ = rt.effective_credit_cap(used=used)
        why = rt.reservations.try_reserve(owner, course=target["course_id"], credits=0, slots=target["slots"],
                                          parse_ok=bool(target["parse_ok"]), used=used, cap=cap,
                                          item_id=item["id"] if item else None)
        if why:
            return rt.executor._blocked(rt._blank_attempt(tgt, item, action="transfer", trigger=trigger),
                                        f"Sổ giữ chỗ chặn: {why}.")
        rt._expected_removals.add(held["class_id"])
        att = rt.executor.run(action="transfer", objs=[cls_obj], target=tgt,
                              item_id=item["id"] if item else None, trigger=trigger, courses=[target["course_id"]],
                              old_class_id=held["class_id"], attempt_id=owner, lock_held=True, authorize=authorize)
        if att["outcome"] != "verified" and att["outcome"] != "unconfirmed":
            rt._expected_removals.discard(held["class_id"])
        if item:
            it = rt.store.plan_item(item["id"]) or item
            if att["outcome"] == "verified":
                self._mark_swap_destination(it, target["class_id"])
            elif att["outcome"] == "rejected":
                self._after_target_rejected(it, target, att)
        rt._emit_plan()
        return att

    def _after_target_rejected(self, it: dict, target: dict, att: dict) -> None:
        rt = self.rt
        rank = next((o["rank"] for o in it["options"] if o["class_id"] == target["class_id"]), None)
        if att.get("kind") == "full":
            rt.mark_class_full(target["class_id"], att.get("seat_sample"))
        elif rank is not None:
            rt.store.update_option(it["id"], rank, stopped_reason=att.get("reason") or "Portal từ chối")

    def cross(self, item: dict | None, held: dict, target: dict, trigger: str, *, authorize=None) -> list[dict]:
        rt = self.rt
        item_id = item["id"] if item else None
        owner, reg_id = new_id("chain"), new_id("att")
        session, context = rt.session, rt.registered_context()
        courses = [c for c in (held.get("course_id"), target.get("course_id")) if c]

        def blocked(why):
            return [rt.executor._blocked(rt._blank_attempt(self._target(held), item, action="remove", trigger=trigger), why)]

        if not rt.locks.try_acquire(owner, item_id=item_id, courses=courses):
            return blocked("Đang có lệnh ghi khác cho mục hoặc môn này.")

        def check_ready():
            self._check_context(session, context)
            if authorize:
                authorize()

        chain: list[dict] = []
        reg = None
        try:
            reason = self.cross_precheck(held, target)
            if reason:
                return blocked(f"Tiền kiểm đổi lớp: {reason} Không hủy.")
            y_rm_obj = self._remove_obj(held["class_id"])
            x_obj = self._class_obj(target["class_id"], target.get("course_id"), target.get("regist_type"))
            if not y_rm_obj or not x_obj:
                return blocked("Thiếu đối tượng lớp để đổi lớp.")
            used = rt.credits_used()
            held_cr, target_cr = rt.class_credits(held), rt.class_credits(target)
            cap, _ = rt.effective_credit_cap(used=used)
            reason = rt.reservations.try_reserve(
                reg_id, course=target["course_id"], credits=target_cr, slots=target["slots"],
                parse_ok=bool(target["parse_ok"]), used=used - held_cr if used is not None and held_cr is not None else None,
                cap=cap, item_id=item_id)
            if reason:
                return blocked(f"Sổ giữ chỗ chặn: {reason}.")
            rt._expected_removals.add(held["class_id"])

            def authorize_stage(removing):
                with rt.lock:
                    check_ready()
                    if removing:
                        ok, why = rt.gate.allows("regist", rt.semester_key(), target.get("regist_type") or "")
                        if not ok:
                            raise rt.Blocked(why)
                        row = self._remove_obj(held["class_id"])
                        if not adapter.row_allows(row, adapter.F_ROW_DELETE) or adapter.is_parent_or_child(row):
                            raise rt.Blocked("Dòng đã đăng ký không còn cho phép hủy (IsDelete=false hoặc thiếu dòng).")
                    if trigger == "upgrade":
                        current = self._upgrade_target(target)
                        reason = self.cross_precheck(held, current, reservation_id=reg_id, removing=removing)
                        if reason:
                            raise rt.Blocked(reason)

            rm = rt.executor.run(action="remove", objs=[y_rm_obj], target=self._target(held), item_id=item_id,
                                 trigger=trigger, courses=courses, lock_held=True, verify=False,
                                 authorize=lambda: authorize_stage(True), swap_target_class_id=target["class_id"],
                                 rollback_credits=held_cr)
            chain.append(rm)
            if rm["outcome"] != "sent":
                if rm["outcome"] != "unconfirmed":
                    rt._expected_removals.discard(held["class_id"])
                if item and rm["outcome"] == "rejected":
                    self._after_target_rejected(rt.store.plan_item(item_id), target,
                                                {"kind": "unknown", "reason": f"Hủy {held['class_id']} bị từ chối: {rm.get('reason')}"})
                return chain
            reg = rt.executor.run(action="regist", objs=[x_obj], target=self._target(target), item_id=item_id,
                                  trigger=trigger, courses=courses, parent_attempt_id=rm["attempt_id"], lock_held=True,
                                  authorize=lambda: authorize_stage(False), attempt_id=reg_id)
            chain.append(reg)
            self._settle_remove(rm, held)
            if rm["outcome"] == "unconfirmed" or reg["outcome"] == "unconfirmed":
                return chain
            if reg["outcome"] == "verified":
                if item:
                    self._mark_swap_destination(rt.store.plan_item(item_id), target["class_id"])
                rt.notifier.notify("swapped", f"Đã đổi {held['class_id']} → {target['class_id']}")
                return chain
            if item and reg["outcome"] == "rejected":
                self._after_target_rejected(rt.store.plan_item(item_id), target, reg)
            chain.extend(self.rollback(item_id, held, rm["attempt_id"], courses, lock_held=True))
            return chain
        finally:
            if not reg or reg["outcome"] != "unconfirmed":
                rt.reservations.release(reg_id)
            rt.locks.release(owner)
            rt._emit_plan()

    def _check_context(self, session, context: tuple) -> None:
        if session is not self.rt.session or self.rt._stopping.is_set() or context != self.rt.registered_context():
            raise self.rt.Blocked("Đợt, chương trình hoặc học kỳ đã đổi; dừng chuỗi đổi lớp.")

    def _settle_remove(self, rm: dict, held: dict) -> None:
        rt = self.rt
        context = (rm["turn_id"], rm["program_id"], rm["semester_key"])
        snap = rt.registered_sync.fresh(time.time()) if context == rt.registered_context() else None
        if snap and snap.valid and snap.turn_id and snap.context == context and held["class_id"] not in snap.ids:
            fields = {"outcome": "verified", "reason": None}
        else:
            fields = {"outcome": "unconfirmed", "reason": "Đọc lại chưa xác nhận lớp cũ đã rời đúng đợt đổi lớp."}
        fields["outcome_at"] = time.time()
        rt.store.update_attempt(rm["attempt_id"], **fields)
        evidence.record_settled(rt.store, rm, fields["outcome"], "readback")
        rm.update(fields)
        rt.publish("attempt", rt.attempt_view(rm))

    def _transfer_schedule_reason(self, held: dict, target: dict) -> str | None:
        rt = self.rt
        if not target.get("parse_ok"):
            return f"Lịch của {target['class_id']} không đọc được (bất biến 12)."
        if not target["slots"]:
            return None
        for row in rt.store.registered(rt.semester_key()):
            if row["class_id"] in (held["class_id"], target["class_id"]):
                continue
            if row.get("parse_ok") and not row["slots"]:
                continue
            if not row.get("parse_ok") or schedule.overlap_weeks(target["slots"], row["slots"]):
                return f"{target['class_id']} trùng (hoặc không kiểm được) với lớp {row['class_id']}."
        return None

    def upgrade_candidate(self, it: dict) -> tuple[dict, dict, str] | None:
        rt = self.rt
        if (self.locked() or it["mode"] != "auto" or it["state"] != "held"
                or it["held_rank"] is None or it["held_rank"] == 0):
            return None
        held = rt.resolve_registered_class(it["held_class_id"])
        if not held or adapter.is_parent_or_child(held.get("raw")) or adapter.is_parent_or_child(self._remove_obj(held["class_id"])):
            return None
        for o in it["options"]:
            if o["rank"] >= it["held_rank"]:
                break
            if o["stopped_reason"]:
                continue
            same = o["course_id"] == held["course_id"]
            if (same and not it["upgrade_same"]) or (not same and not it["upgrade_cross"]):
                continue
            if self._upgrade_seat_reason(o["class_id"]):
                continue
            target = rt.find_class(o["class_id"], o["regist_type"])
            if not target or adapter.is_parent_or_child(rt.raw.get(o["class_id"]) or target.get("raw")):
                continue
            if same:
                ok, _ = rt.gate.allows("transfer", rt.semester_key(), o["regist_type"])
                row = self._remove_obj(held["class_id"])
                if not ok or row is None or not adapter.row_allows(row, adapter.F_ROW_TRANSFER):
                    continue
                reason = self._transfer_schedule_reason(held, target)
                if reason:
                    self.note_blocked(it, held, target, reason, "upgrade")
                    continue
            else:
                reason = self.cross_precheck(held, target)
                if reason:
                    self.note_blocked(it, held, target, reason, "upgrade")
                    continue
            return held, target, "same" if same else "cross"
        return None

    def _upgrade_target(self, target: dict) -> dict:
        rt = self.rt
        current = rt.find_class(target["class_id"], target["regist_type"])
        if (not current or current["course_id"] != target["course_id"]
                or adapter.is_parent_or_child(rt.raw.get(target["class_id"]) or current.get("raw"))):
            raise rt.Blocked("Lớp đích vừa đổi hoặc không còn phù hợp.")
        return current

    def run_upgrade(self, it: dict, held: dict, target: dict, kind: str, *, authorize) -> None:
        if self.locked():
            return
        if kind == "same":
            self.transfer(it, held, target, "upgrade", authorize=authorize)
        else:
            self.cross(it, held, target, "upgrade", authorize=authorize)
