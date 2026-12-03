from __future__ import annotations

import logging
import time

from neu import adapter, schedule
from neu.engine import ApiError, _num
from neu.engine.budget import PRIO_READBACK
from neu.portal import READ_ONLY_REASON
from neu.store import new_id

log = logging.getLogger("neu.runtime")


class ActionsMixin:
    def _capability_check(self) -> None:
        if self.portal.destructive_manual_locked:
            raise ApiError(403, "capability_locked", adapter.DESTRUCTIVE_MANUAL_LOCK_REASON)
        if self.portal.read_only:
            raise ApiError(403, "capability_locked", READ_ONLY_REASON)

    def drop(self, body: dict) -> dict:
        self._capability_check()
        self._require_session()
        cid = str(body.get("class_id") or "")
        if cid not in self.registered_ids():
            raise ApiError(409, "not_registered", "Lớp này không có trong danh sách đã đăng ký mới nhất.")
        item = next((it for it in self._active_items() if it["held_class_id"] == cid), None)
        if item and item["state"] == "unconfirmed":
            raise ApiError(409, "item_locked", "Mục đang chờ đối soát (bất biến 5).")
        if self.startup_pending():
            raise ApiError(409, "reconcile_pending", "Đang đối soát lệnh chưa rõ kết quả sau khởi động.")
        att = self.swaps.drop(cid, item)
        return {"attempt": self.attempt_view(att), "plan_item": self.item_view(item["id"]) if item else None}

    def swap(self, body: dict) -> dict:
        self._capability_check()
        self._require_session()
        context = self.read_context()
        session, program, key, _ = context
        from_cid = str(body.get("from_class_id") or "")
        to_cid = str(body.get("to_class_id") or "")
        src = self.resolve_registered_class(from_cid, body.get("from_regist_type"))
        dst = self.find_class(to_cid, body.get("to_regist_type"))
        if src and not dst and src.get("course_id") and session and program and key:
            rtype = body.get("to_regist_type") or src.get("regist_type") or ""
            rows, _ = self.fetch_course_classes(session, program, rtype or adapter.DEFAULT_REGIST_TYPE,
                                                src["course_id"], priority=PRIO_READBACK, store_regist_type="")
            with self.lock:
                if context != self.read_context():
                    raise ApiError(409, "setup_incomplete", "Chương trình hoặc học kỳ vừa đổi; chọn lại lớp.")
                if rows:
                    siblings = [row for row in rows if row["course_id"] == src["course_id"]]
                    self.store.upsert_classes(key, siblings)
                    for row in siblings:
                        self.raw.setdefault(row["class_id"], row["raw"])
                    dst = next((row for row in siblings if row["class_id"] == to_cid), None)
        if not src or not dst:
            raise ApiError(404, "class_not_found", "Không tìm thấy lớp nguồn hoặc đích.")
        if src["class_id"] not in self.registered_ids():
            raise ApiError(409, "not_registered", "Lớp nguồn không có trong danh sách đã đăng ký mới nhất.")
        if self.startup_pending():
            raise ApiError(409, "reconcile_pending", "Đang đối soát lệnh chưa rõ kết quả sau khởi động.")
        item = next((it for it in self._active_items() if it["held_class_id"] == src["class_id"]), None)
        if item and item["state"] == "unconfirmed":
            raise ApiError(409, "item_locked", "Mục đang chờ đối soát (bất biến 5).")
        if adapter.is_parent_or_child(src.get("reg_raw") or src.get("raw")) or adapter.is_parent_or_child(dst.get("raw")):
            att = self.executor._blocked(self._blank_attempt(
                {"class_id": dst["class_id"], "course_id": dst["course_id"], "regist_type": dst["regist_type"]},
                item, action="transfer" if src["course_id"] == dst["course_id"] else "remove"),
                "Lớp có lớp con thực hành/bài tập; không gửi đổi lớp.")
            return {"attempts": [self.attempt_view(att)], "plan_item": self.item_view(item["id"]) if item else None}
        def authorize():
            if context != self.read_context():
                raise self.Blocked("Chương trình hoặc học kỳ vừa đổi; chọn lại lớp.")

        if src["course_id"] == dst["course_id"]:
            ok, why = self.gate.allows("transfer", self.semester_key())
            if not ok:
                raise ApiError(409, "gate_closed", f"Cổng chưa cho phép chuyển lớp: {why}")
            atts = [self.swaps.transfer(item, src, dst, "manual", authorize=authorize,
                                        acknowledge_warnings=bool(body.get("acknowledge_warnings")))]
        else:
            if not body.get("confirm_cross_course_risk"):
                raise ApiError(400, "confirm_required", "Đổi khác môn có thể mất cả hai lớp; cần xác nhận rủi ro.")
            atts = self.swaps.cross(item, src, dst, "manual", authorize=authorize)
        return {"attempts": [self.attempt_view(a) for a in atts],
                "plan_item": self.item_view(item["id"]) if item else None}

    def bot_retry(self) -> dict:
        self.budget.reset_circuit()
        self._circuit_alerted = False
        if self.watch:
            self.watch.wake()
        for alert in self.alerts():
            if alert["kind"] == "circuit_open":
                self.clear_alert(alert["id"])
        self.publish("health", self.health_view())
        return {"ok": True}

    def _sample(self, cls: dict, *, refresh_if_stale: bool) -> tuple[dict, dict | None]:
        cid = cls["class_id"]
        live = self.seats.get(cid)
        interval = (self.watch.actual_interval if self.watch else None) or self.loop_config["watch_interval"]
        fresh = live is not None and time.time() - live["updated_at"] <= 2 * interval and cid in self.plan_class_ids()
        context = self.read_context()
        if refresh_if_stale and not fresh and all(context[:2]):
            started = time.time()
            rows, _ = self.fetch_course_classes(context[0], context[1], cls["regist_type"], cls["course_id"],
                                                priority=PRIO_READBACK)
            with self.lock:
                if context != self.read_context():
                    raise ApiError(409, "setup_incomplete", "Chương trình hoặc học kỳ vừa đổi; chọn lại lớp.")
                if rows is not None:
                    self.apply_seat_round([(rows, None)], [(cls["course_id"], cls["regist_type"])], ts=started)
                    live = self.seats.get(cid)
        if live is None:
            live = {"empty": cls.get("empty"), "current": cls.get("current"), "max": cls.get("max"),
                    "updated_at": cls.get("updated_at")}
        return live, self.raw.get(cid) or cls.get("raw")

    def _local_checks(self, cls: dict, *, include_reservations: bool) -> dict:
        reg = [r for r in self.store.registered(self.semester_key()) if r["class_id"] != cls["class_id"]]
        conflicts = []
        cls_empty = bool(cls.get("parse_ok")) and not (cls.get("slots") or [])
        for r in reg:
            rc = self.find_class(r["class_id"]) or {}
            name = rc.get("course_name") or (r.get("raw") or {}).get(adapter.F_CLASS_NAME) or r["class_id"]
            if r.get("course_id") and r["course_id"] == cls["course_id"]:
                conflicts.append(f"Đã đăng ký môn này ở lớp {r['class_id']}")
                continue
            if cls_empty or (r.get("parse_ok") and not (r.get("slots") or [])):
                continue
            if cls.get("parse_ok") and not r.get("parse_ok"):
                conflicts.append(f"Không kiểm được trùng với lớp đã ĐK có lịch lỗi ({name})")
            elif cls.get("parse_ok"):
                weeks = schedule.overlap_weeks(cls["slots"], r["slots"])
                if weeks:
                    conflicts.append(f"{name} ({r['class_id']}) · {schedule.format_weeks(weeks)}")
        used = self.credits_used()
        cap, _ = self.effective_credit_cap(used=used)
        credits = self.class_credits(cls)
        reserved = self.reservations.total_credits() if include_reservations else 0
        exceeded = used is not None and credits is not None and used + reserved + credits > cap
        note = (f"Không rõ số tín chỉ lớp (trần {cap} TC)" if credits is None
                else f"{used:g} + {credits:g} = {used + credits:g} / {cap} TC" if used is not None
                else f"Chưa rõ tín chỉ đã dùng (trần {cap} TC)")
        return {"parse_ok": bool(cls.get("parse_ok")), "conflicts": conflicts, "credit_exceeded": exceeded,
                "credit_note": note, "used": used, "cap": cap, "credits": credits}

    def check_exits_class(self, raw: dict | None) -> dict | None:
        if not raw or not self.session or not self.program_id():
            return None
        try:
            r = self.session.read("POST", adapter.EP_CHECK_EXITS, params={"StudyProgramID": self.program_id()},
                                  json=[raw], priority=PRIO_READBACK)
            if r.status == 200 and r.json_ok and isinstance(r.data, dict):
                return r.data
            return None
        except Exception as e:
            log.warning("hỏi tiền kiểm server lỗi: %s", type(e).__name__)
            return None

    def precheck(self, body: dict) -> dict:
        self._require_session()
        context = self.read_context()
        session, program, _, _ = context
        self._assert_action_context(context)
        cls = self.find_class(str(body.get("class_id") or ""), body.get("regist_type"))
        if not cls:
            raise ApiError(404, "class_not_found", "Không tìm thấy lớp trong danh mục học kỳ đang soạn.")
        live, raw = self._sample(cls, refresh_if_stale=True)
        if not raw:
            raise ApiError(409, "no_class_object", "Chưa có đối tượng lớp để hỏi server; bấm làm mới danh mục.")
        self._assert_action_context(context)
        try:
            r = session.read("POST", adapter.EP_CHECK_EXITS, params={"StudyProgramID": program},
                             json=[raw], priority=PRIO_READBACK)
        except Exception as e:
            raise ApiError(502, "precheck_failed", f"Không hỏi được server trước khi đăng ký ({type(e).__name__}).") from e
        if r.status != 200 or not r.json_ok or not isinstance(r.data, dict):
            msg = (f"Server trả lỗi HTTP {r.status} khi kiểm tra trước." if r.status != 200
                   else "Server trả dữ liệu kiểm tra trước không đúng dạng.")
            raise ApiError(502, "precheck_failed", msg)
        self._assert_action_context(context)
        server = r.data
        allowed, reason = self.gate.allows("regist", self.semester_key())
        local = self._local_checks(cls, include_reservations=True)
        is_full = bool(server.get(adapter.F_CHK_FULL))
        is_conflict = bool(server.get(adapter.F_CHK_CONFLICT))
        is_pc = adapter.is_parent_or_child(raw)
        message = server.get(adapter.F_CHK_MESSAGE) or ("Hợp lệ: còn chỗ" if not (is_full or is_conflict) else "")
        age = round(time.time() - live["updated_at"], 2) if live.get("updated_at") else None
        result = {
            "class_id": cls["class_id"], "regist_type": cls["regist_type"],
            "ok": bool(allowed and not is_full and not is_conflict and not is_pc and local["parse_ok"]
                       and not local["conflicts"] and not local["credit_exceeded"]
                       and local["used"] is not None and local["credits"] is not None),
            "gate_open": allowed, "gate_reason": reason,
            "server_check": {"is_full": is_full, "is_conflict": is_conflict, "message": message},
            "local_check": {"parse_ok": local["parse_ok"], "conflicts": local["conflicts"],
                            "credit_exceeded": local["credit_exceeded"], "credit_note": local["credit_note"],
                            "credit_unknown": local["used"] is None or local["credits"] is None,
                            "is_parent_child": is_pc, "empty": live.get("empty"), "age_seconds": age},
            "precheck_id": new_id("pre"),
        }
        with self.lock:
            self._assert_action_context(context)
            self._prechecks[(cls["class_id"], cls["regist_type"])] = (time.time(), result)
        return result

    def _assert_action_context(self, context: tuple) -> None:
        if context[0] is None or context != self.read_context():
            raise ApiError(409, "setup_incomplete", "Chương trình hoặc học kỳ vừa đổi; chọn lại lớp.")

    PRECHECK_TTL = 30.0

    def register(self, body: dict) -> dict:
        self._require_session()
        context = self.read_context()
        self._assert_action_context(context)
        if self.startup_pending():
            cls0 = self.find_class(str(body.get("class_id") or ""), body.get("regist_type")) or {}
            target0 = {"class_id": body.get("class_id"), "course_id": cls0.get("course_id"),
                       "regist_type": cls0.get("regist_type") or body.get("regist_type")}
            return self._manual_result(self.executor._blocked(
                self._blank_attempt(target0, None), "Đang đối soát lệnh chưa rõ kết quả sau khởi động; chưa gửi lệnh mới."), None)
        cls = self.find_class(str(body.get("class_id") or ""), body.get("regist_type"))
        if not cls:
            raise ApiError(404, "class_not_found", "Không tìm thấy lớp trong danh mục học kỳ đang soạn.")
        item, rank = self._item_of(cls["class_id"], body.get("item_id"))
        target = {"class_id": cls["class_id"], "course_id": cls["course_id"], "regist_type": cls["regist_type"]}
        if self.portal.read_only:
            return self._manual_result(self.executor._blocked(
                self._blank_attempt(target, item), "Ứng dụng đang chạy ở chế độ chỉ đọc."), item)
        if item and item["state"] == "unconfirmed":
            return self._manual_result(self.executor._blocked(self._blank_attempt(target, item), "Mục đang chờ đối soát (bất biến 5)."), item)
        live, raw = self._sample(cls, refresh_if_stale=False)
        if adapter.is_parent_or_child(raw or cls.get("raw")):
            return self._manual_result(self.executor._blocked(
                self._blank_attempt(target, item),
                "Lớp có lớp con thực hành/bài tập (NumberOfChilds/ParentID); app chặn gửi cả tay lẫn tự động."), item)
        precheck_key = (cls["class_id"], cls["regist_type"])
        cached = self._prechecks.pop(precheck_key, None)
        if cached and time.time() - cached[0] <= self.PRECHECK_TTL and (not body.get("precheck_id")
                                                                         or body["precheck_id"] == cached[1]["precheck_id"]):
            pre = cached[1]
        else:
            pre = self.precheck({"class_id": cls["class_id"], "regist_type": cls["regist_type"]})
            self._prechecks.pop(precheck_key, None)
        self._assert_action_context(context)
        if not pre["gate_open"]:
            return self._manual_result(self.executor._blocked(self._blank_attempt(target, item),
                                                              f"Cổng chưa cho phép: {pre['gate_reason']}"), item)
        if pre["local_check"].get("is_parent_child"):
            return self._manual_result(self.executor._blocked(
                self._blank_attempt(target, item),
                "Lớp có lớp con thực hành/bài tập; app chặn gửi cả tay lẫn tự động."), item)
        problems = []
        if pre["server_check"]["is_full"]:
            problems.append("server báo lớp đầy")
        if pre["server_check"]["is_conflict"]:
            problems.append("server báo trùng lịch")
        if not pre["local_check"]["parse_ok"]:
            problems.append("lịch không đọc được")
        if pre["local_check"]["conflicts"]:
            problems.append("trùng lớp đã đăng ký")
        if pre["local_check"].get("credit_unknown"):
            return self._manual_result(self.executor._blocked(
                self._blank_attempt(target, item), pre["local_check"]["credit_note"]), item)
        if pre["local_check"]["credit_exceeded"]:
            return self._manual_result(self.executor._blocked(
                self._blank_attempt(target, item), "Lệnh vượt trần tín chỉ nên không thể gửi."), item)
        if problems and not body.get("acknowledge_warnings"):
            return self._manual_result(self.executor._blocked(self._blank_attempt(target, item),
                                       "Hỏi server trước báo: " + "; ".join(problems) + ". Chưa gửi; xác nhận 'Vẫn gửi' để gửi."), item)
        attempt_id = new_id("att")
        item_id = item["id"] if item else None
        courses = [cls["course_id"]]
        if not self.locks.try_acquire(attempt_id, item_id=item_id, courses=courses):
            return self._manual_result(self.executor._blocked(
                self._blank_attempt(target, item), "Đang có lệnh ghi khác cho mục hoặc môn này."), item)
        attempt = None
        try:
            self._assert_action_context(context)
            _, raw = self._sample(cls, refresh_if_stale=False)
            local = self._local_checks(cls, include_reservations=False)
            why = self.reservations.try_reserve(attempt_id, course=cls["course_id"], credits=local["credits"],
                                                slots=cls["slots"], parse_ok=bool(cls["parse_ok"]),
                                                used=local["used"], cap=local["cap"], item_id=item_id)
            if why:
                return self._manual_result(self.executor._blocked(
                    self._blank_attempt(target, item), f"Sổ giữ chỗ chặn: {why}."), item)

            def authorize():
                if context != self.read_context():
                    raise self.Blocked("Chương trình hoặc học kỳ vừa đổi; chọn lại lớp.")
                used = self.credits_used()
                cap, _ = self.effective_credit_cap(used=used)
                why_live = self.reservations.check(course=cls["course_id"], credits=self.class_credits(cls),
                                                    slots=cls["slots"], parse_ok=bool(cls["parse_ok"]),
                                                    used=used, cap=cap, ignore=attempt_id)
                if why_live:
                    raise self.Blocked(f"Sổ giữ chỗ chặn: {why_live}.")

            attempt = self.executor.run(
                action="regist", objs=[raw], target=target, item_id=item_id, trigger="manual", courses=courses,
                attempt_id=attempt_id, authorize=authorize, lock_held=True)
            self.after_write(attempt, item, rank, manual=True, lock_held=True)
            return self._manual_result(attempt, item)
        finally:
            if not attempt or attempt["outcome"] != "unconfirmed":
                self.reservations.release(attempt_id)
            self.locks.release(attempt_id)

    def _blank_attempt(self, target: dict, item: dict | None, action: str = "regist", trigger: str = "manual") -> dict:
        return {"attempt_id": new_id("att"), "parent_attempt_id": None, "item_id": item["id"] if item else None,
                "class_id": target["class_id"], "course_id": target.get("course_id"),
                "regist_type": target.get("regist_type"), "action": action, "trigger": trigger, "intent_at": time.time(),
                "fired_at": None, "outcome": None, "outcome_at": None, "reconciled": False, "reason": None,
                "http_status": None, "latency_ms": None, "turn_id": self.gate.turn_id(),
                "semester_key": self.semester_key(), "program_id": self.program_id()}

    def _manual_result(self, attempt: dict, item: dict | None) -> dict:
        return {"attempt": self.attempt_view(attempt), "plan_item": self.item_view(item["id"]) if item else None}

    def after_write(self, attempt: dict, item: dict | None, rank: int | None, *, manual: bool = False,
                    after_unknown: bool = False, lock_held: bool = False) -> None:
        outcome, kind = attempt["outcome"], attempt.get("kind")
        cid = attempt["class_id"]
        it = self.store.plan_item(item["id"]) if item is not None else None
        rank = next((o["rank"] for o in it["options"] if o["class_id"] == cid), None) if it else None
        if outcome == "rejected" and kind in ("unknown", "fail_200"):
            cls = self.find_class(cid, attempt.get("regist_type"))
            chk = self.check_exits_class(self.raw.get(cid) or (cls.get("raw") if cls else None))
            if isinstance(chk, dict) and chk.get(adapter.F_CHK_FULL):
                kind = "full"
        absorbed = False if manual else self._false_open_handle(attempt, kind)
        retry_pending = False
        if outcome == "verified":
            with self.lock:
                for k in [x for x in self._unknown_retries if x[1] == cid]:
                    self._unknown_retries.pop(k, None)
            self.notifier.notify("registered", f"Đã đăng ký {cid}", "Readback đã thấy lớp.")
        elif outcome == "rejected":
            self.notifier.notify("rejected", f"Portal từ chối {cid}", attempt.get("reason") or "")
            if kind in ("unknown", "fail_200") and not absorbed:
                if it and rank is not None:
                    with self.lock:
                        key = (it["id"], cid)
                        if not manual:
                            count = (self._unknown_retries.get(key) or {}).get("count", 0) + 1
                            if count <= 3:
                                self._unknown_retries[key] = {"count": count, "next_at": time.time() + 1.0}
                                retry_pending = True
                        if not retry_pending:
                            self._unknown_retries.pop(key, None)
            elif it:
                with self.lock:
                    self._unknown_retries.pop((it["id"], cid), None)
            if kind == "full":
                self.mark_class_full(cid, attempt.get("seat_sample"))
        if it is None:
            if outcome == "rejected" and kind == "already":
                self.registered_sync.read_now()
            self._emit_plan()
            return
        if outcome == "verified":
            self._mark_held(it, cid)
        elif outcome == "rejected":
            if kind == "over_credit":
                self.stop_item_structural(it["id"], attempt.get("reason") or "Vượt trần tín chỉ", lock_held=lock_held)
            elif kind == "already":
                snap = self.registered_sync.read_now()
                if snap.valid and snap.context == self.registered_context() and cid in snap.ids:
                    self._mark_held(it, cid)
                elif rank is not None:
                    self.store.update_option(it["id"], rank, stopped_reason=attempt.get("reason") or "Chưa xác nhận được lớp đã đăng ký.")
            elif absorbed or kind == "full" or retry_pending:
                pass
            elif kind in ("unknown", "fail_200", "conflict", "unauthorized", "forbidden") and rank is not None:
                self.store.update_option(it["id"], rank, stopped_reason=attempt.get("reason") or "Portal từ chối")
            if after_unknown and rank is not None and kind != "full" and not (absorbed or retry_pending):
                self.store.update_option(it["id"], rank, tried_after_unknown=True)
        self._emit_plan()

    def auto_writes_allowed(self) -> bool:
        return (bool(self.setting("auto_register_enabled")) and self.authenticated and self.session is not None
                and not self.startup_pending() and not (self.auth and self.auth.locked)
                and not self.portal.read_only)

    def class_credits(self, cls: dict, option: dict | None = None, *, semester_key: str | None = None) -> float | None:
        cr = _num(cls.get("credits"))
        if cr is not None:
            return cr
        if option is not None:
            ocr = _num(option.get("credits"))
            if ocr is not None:
                return ocr
        key = semester_key or self.semester_key()
        if key:
            for r in self.store.registered(key):
                if r["class_id"] == cls.get("class_id") or (cls.get("course_id") and r.get("course_id") == cls["course_id"]):
                    rcr = _num(r.get("credits"))
                    if rcr is not None:
                        return rcr
            return self._option_credits(cls.get("class_id") or "", cls.get("course_id"), semester_key=key)
        return None

    def structural_reason(self, cls: dict, *, held: str | None = None, option: dict | None = None) -> str | None:
        raw = self.raw.get(cls["class_id"]) or cls.get("raw")
        if adapter.is_parent_or_child(raw):
            return f"Lớp {cls['class_id']} có lớp con thực hành/bài tập; đường tự động không gửi."
        if not cls.get("parse_ok"):
            return f"Lịch của {cls['class_id']} không đọc được; đường tự động không coi đó là không trùng (bất biến 12)."
        key = self.semester_key()
        cls_empty = bool(cls.get("parse_ok")) and not (cls.get("slots") or [])
        for r in self.store.registered(key):
            if r["class_id"] in (cls["class_id"], held):
                continue
            if r.get("course_id") and r["course_id"] == cls["course_id"]:
                return f"Đã đăng ký môn {cls['course_id']} ở lớp {r['class_id']}."
            if cls_empty or (r.get("parse_ok") and not (r.get("slots") or [])):
                continue
            if not r.get("parse_ok"):
                return f"Lịch của lớp đã đăng ký {r['class_id']} không đọc được; không chứng minh được không trùng."
            weeks = schedule.overlap_weeks(cls["slots"], r["slots"])
            if weeks:
                return f"{cls['class_id']} trùng lịch với lớp đã đăng ký {r['class_id']} ({schedule.format_weeks(weeks)})."
        cr = self.class_credits(cls, option=option)
        if cr is None:
            return f"Không rõ số tín chỉ của {cls['class_id']}; đường tự động không tính là 0."
        used = self.credits_used()
        cap, _ = self.effective_credit_cap(used=used)
        if used is not None and used + cr > cap:
            return f"Vượt trần tín chỉ: {used:g} + {cr:g} > {cap}."
        return None

    def seat_signature(self, cid: str) -> tuple:
        with self.lock:
            sample = self.seats.get(cid) or {}
            return sample.get("empty"), sample.get("current")

    def mark_class_full(self, cid: str, sample: tuple | None = None) -> None:
        with self.lock:
            current = self.seat_signature(cid)
            if sample is None or sample == current:
                self.full_marks[cid] = current

    def stop_item_structural(self, item_id: str, reason: str, *, lock_held: bool = False,
                             recheck: bool = False) -> None:
        with self.lock:
            cur = self.store.plan_item(item_id)
            if not cur or cur["state"] != "waiting" or (not lock_held and self.locks.busy_item(item_id)):
                return
            if recheck:
                pick = self.decider.choose(cur, burst=self.gate_burst_active()) or {}
                if "stop" not in pick:
                    return
                reason = pick["stop"]
            self.store.update_item(item_id, state="stopped", stop_reason=reason)
            stops = self.store.get_setting("structural_stops", {}) or {}
            stops[item_id] = reason
            self.store.set_setting("structural_stops", stops)
        self._emit_plan()

    def reopen_structural_stops(self) -> None:
        with self.lock:
            stops = self.store.get_setting("structural_stops", {}) or {}
            if not stops:
                return
            for item_id, reason in stops.items():
                it = self.store.plan_item(item_id)
                if it and it["state"] == "stopped" and it["stop_reason"] == reason:
                    self.store.update_item(item_id, state="waiting", stop_reason=None)
            self.store.set_setting("structural_stops", {})
        self._emit_plan()

    def ineffective_count(self, item_id: str, class_id: str) -> int:
        row = self.store.query_one(
            "SELECT COUNT(*) AS n FROM attempts WHERE item_id=? AND class_id=? AND action='regist' AND reconciled=1"
            " AND outcome='rejected' AND reason LIKE 'Đối soát:%'", (item_id, class_id))
        return int(row["n"]) if row else 0

    def had_ineffective(self, item_id: str, class_id: str) -> bool:
        return self.ineffective_count(item_id, class_id) > 0

    def auto_precheck_status(self, cls: dict) -> str:
        res = self.check_exits_class(self.raw.get(cls["class_id"]) or cls.get("raw"))
        if not isinstance(res, dict):
            return "error"
        if res.get(adapter.F_CHK_FULL) is True or adapter.classify_rejection(str(res.get(adapter.F_CHK_MESSAGE) or "")) == "full":
            return "full"
        if res.get(adapter.F_CHK_CONFLICT) is True:
            return "conflict"
        if res.get(adapter.F_CHK_FULL) is False and res.get(adapter.F_CHK_CONFLICT) is False:
            return "ok"
        return "error"
