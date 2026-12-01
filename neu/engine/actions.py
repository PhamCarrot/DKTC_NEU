from __future__ import annotations

import logging
import threading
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
        from_cid = str(body.get("from_class_id") or "")
        to_cid = str(body.get("to_class_id") or "")
        src = self.resolve_registered_class(from_cid, body.get("from_regist_type"))
        dst = self.find_class(to_cid, body.get("to_regist_type"))
        if src and not dst and src.get("course_id") and self.session and self.program_id():
            rtype = body.get("to_regist_type") or src.get("regist_type") or ""
            rows, _ = self.fetch_course_classes(self.session, self.program_id(), rtype or adapter.DEFAULT_REGIST_TYPE,
                                                src["course_id"], priority=PRIO_READBACK, store_regist_type=rtype)
            if rows and self.semester_key():
                self.store.upsert_classes(self.semester_key(), rows)
                for row in rows:
                    self.raw[row["class_id"]] = row["raw"]
                dst = self.find_class(to_cid, rtype or None) or self.find_class(to_cid)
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
                "Lớp có lớp con thực hành/bài tập; không gửi đổi lớp (Q4).")
            return {"attempts": [self.attempt_view(att)], "plan_item": self.item_view(item["id"]) if item else None}
        if src["course_id"] == dst["course_id"]:
            ok, why = self.gate.allows("transfer", self.semester_key())
            if not ok:
                raise ApiError(409, "gate_closed", f"Cổng chưa cho phép chuyển lớp: {why}")
            atts = [self.swaps.transfer(item, src, dst, "manual")]
        else:
            if not body.get("confirm_cross_course_risk"):
                raise ApiError(400, "confirm_required", "Đổi khác môn có thể mất cả hai lớp; cần xác nhận rủi ro.")
            reason = self.swaps.cross_precheck(src, dst)
            if reason:
                att = self.executor._blocked(self._blank_attempt(
                    {"class_id": src["class_id"], "course_id": src["course_id"], "regist_type": src["regist_type"]},
                    item, action="remove"), f"Tiền kiểm đổi lớp: {reason} Không hủy.")
                atts = [att]
            else:
                atts = self.swaps.cross(item, src, dst, "manual")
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
        if refresh_if_stale and not fresh and self.session and self.program_id():
            rows, _ = self.fetch_course_classes(self.session, self.program_id(), cls["regist_type"], cls["course_id"],
                                                priority=PRIO_READBACK)
            if rows is not None:
                self.apply_seat_round([(rows, None)], [(cls["course_id"], cls["regist_type"])], ts=time.time())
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
            if cls.get("parse_ok") and r.get("parse_ok"):
                weeks = schedule.overlap_weeks(cls["slots"], r["slots"])
                if weeks:
                    conflicts.append(f"{name} ({r['class_id']}) · {schedule.format_weeks(weeks)}")
        used = self.credits_used()
        cap, _ = self.effective_credit_cap(used=used)
        credits = self.class_credits(cls)
        reserved = self.reservations.total_credits() if include_reservations else 0
        exceeded = used is not None and (credits is None or used + reserved + credits > cap)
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
        session = self._require_session()
        cls = self.find_class(str(body.get("class_id") or ""), body.get("regist_type"))
        if not cls:
            raise ApiError(404, "class_not_found", "Không tìm thấy lớp trong danh mục học kỳ đang soạn.")
        live, raw = self._sample(cls, refresh_if_stale=True)
        if not raw:
            raise ApiError(409, "no_class_object", "Chưa có đối tượng lớp để hỏi server; bấm làm mới danh mục.")
        try:
            r = session.read("POST", adapter.EP_CHECK_EXITS, params={"StudyProgramID": self.program_id()},
                             json=[raw], priority=PRIO_READBACK)
        except Exception as e:
            raise ApiError(502, "precheck_failed", f"Không hỏi được server trước khi đăng ký ({type(e).__name__}).") from e
        if r.status != 200 or not r.json_ok or not isinstance(r.data, dict):
            msg = (f"Server trả lỗi HTTP {r.status} khi kiểm tra trước." if r.status != 200
                   else "Server trả dữ liệu kiểm tra trước không đúng dạng.")
            raise ApiError(502, "precheck_failed", msg)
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
                       and not local["conflicts"] and not local["credit_exceeded"]),
            "gate_open": allowed, "gate_reason": reason,
            "server_check": {"is_full": is_full, "is_conflict": is_conflict, "message": message},
            "local_check": {"parse_ok": local["parse_ok"], "conflicts": local["conflicts"],
                            "credit_exceeded": local["credit_exceeded"], "credit_note": local["credit_note"],
                            "is_parent_child": is_pc, "empty": live.get("empty"), "age_seconds": age},
            "precheck_id": new_id("pre"),
        }
        self._prechecks[cls["class_id"]] = (time.time(), result)
        return result

    PRECHECK_TTL = 30.0

    def register(self, body: dict) -> dict:
        self._require_session()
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
        if item and item["state"] == "unconfirmed":
            return self._manual_result(self.executor._blocked(self._blank_attempt(target, item), "Mục đang chờ đối soát (bất biến 5)."), item)
        live, raw = self._sample(cls, refresh_if_stale=False)
        if adapter.is_parent_or_child(raw or cls.get("raw")):
            return self._manual_result(self.executor._blocked(
                self._blank_attempt(target, item),
                "Lớp có lớp con thực hành/bài tập (NumberOfChilds/ParentID); app chặn gửi cả tay lẫn tự động (Q4)."), item)
        cached = self._prechecks.pop(cls["class_id"], None)
        if cached and time.time() - cached[0] <= self.PRECHECK_TTL and (not body.get("precheck_id")
                                                                         or body["precheck_id"] == cached[1]["precheck_id"]):
            pre = cached[1]
        else:
            pre = self.precheck({"class_id": cls["class_id"], "regist_type": cls["regist_type"]})
            self._prechecks.pop(cls["class_id"], None)
        if not pre["gate_open"]:
            return self._manual_result(self.executor._blocked(self._blank_attempt(target, item),
                                                              f"Cổng chưa cho phép: {pre['gate_reason']}"), item)
        if pre["local_check"].get("is_parent_child"):
            return self._manual_result(self.executor._blocked(
                self._blank_attempt(target, item),
                "Lớp có lớp con thực hành/bài tập; app chặn gửi cả tay lẫn tự động (Q4)."), item)
        problems = []
        if pre["server_check"]["is_full"]:
            problems.append("server báo lớp đầy")
        if pre["server_check"]["is_conflict"]:
            problems.append(f"server báo trùng lịch ({pre['server_check']['message']})")
        if not pre["local_check"]["parse_ok"]:
            problems.append("lịch không đọc được")
        if pre["local_check"]["conflicts"]:
            problems.append("trùng lớp đã đăng ký")
        if pre["local_check"]["credit_exceeded"]:
            problems.append("vượt trần tín chỉ")
        if problems and not body.get("acknowledge_warnings"):
            return self._manual_result(self.executor._blocked(self._blank_attempt(target, item),
                                       "Hỏi server trước báo: " + "; ".join(problems) + ". Chưa gửi; xác nhận 'Vẫn gửi' để gửi."), item)
        live, raw = self._sample(cls, refresh_if_stale=False)
        local = self._local_checks(cls, include_reservations=False)
        attempt_id = new_id("att")
        why = self.reservations.try_reserve(attempt_id, course=cls["course_id"], credits=local["credits"],
                                            slots=cls["slots"], parse_ok=bool(cls["parse_ok"]),
                                            used=local["used"], cap=local["cap"],
                                            item_id=item["id"] if item else None)
        if why:
            return self._manual_result(self.executor._blocked(self._blank_attempt(target, item), f"Sổ giữ chỗ chặn: {why}."), item)
        attempt = self.executor.run(
            action="regist", objs=[raw], target=target, item_id=item["id"] if item else None, trigger="manual",
            courses=[cls["course_id"]], attempt_id=attempt_id)
        self.after_write(attempt, item, rank, manual=True)
        return self._manual_result(attempt, item)

    def _blank_attempt(self, target: dict, item: dict | None, action: str = "regist", trigger: str = "manual") -> dict:
        return {"attempt_id": new_id("att"), "parent_attempt_id": None, "item_id": item["id"] if item else None,
                "class_id": target["class_id"], "course_id": target.get("course_id"),
                "regist_type": target.get("regist_type"), "action": action, "trigger": trigger, "intent_at": time.time(),
                "fired_at": None, "outcome": None, "outcome_at": None, "reconciled": False, "reason": None,
                "http_status": None, "latency_ms": None, "turn_id": self.gate.turn_id(), "semester_key": self.semester_key()}

    def _manual_result(self, attempt: dict, item: dict | None) -> dict:
        return {"attempt": self.attempt_view(attempt), "plan_item": self.item_view(item["id"]) if item else None}

    def after_write(self, attempt: dict, item: dict | None, rank: int | None, *, manual: bool = False) -> None:
        outcome, kind = attempt["outcome"], attempt.get("kind")
        cid = attempt["class_id"]
        absorbed = False if manual else self._false_open_handle(attempt, kind)
        retry_pending = False
        if outcome == "verified":
            for k in [x for x in self._unknown_retries if x[1] == cid]:
                self._unknown_retries.pop(k, None)
            self.notifier.notify("registered", f"Đã đăng ký {cid}", "Readback đã thấy lớp.")
        elif outcome == "rejected":
            self.notifier.notify("rejected", f"Portal từ chối {cid}", attempt.get("reason") or "")
            if kind in ("unknown", "fail_200") and not absorbed:
                cls = self.find_class(cid, attempt.get("regist_type"))
                chk = self.check_exits_class(self.raw.get(cid) or (cls.get("raw") if cls else None))
                if isinstance(chk, dict) and chk.get(adapter.F_CHK_FULL):
                    kind = "full"
                    if item:
                        self._unknown_retries.pop((item["id"], cid), None)
                elif not manual and item is not None and rank is not None:
                    rk = (item["id"], cid)
                    cur = self._unknown_retries.get(rk) or {"count": 0, "next_at": 0.0}
                    nxt = cur["count"] + 1
                    if nxt <= 3:
                        self._unknown_retries[rk] = {"count": nxt, "next_at": time.time() + 1.0}
                        timer = threading.Timer(1.02, self.decider.kick)
                        timer.daemon = True
                        timer.start()
                        retry_pending = True
                    else:
                        self._unknown_retries.pop(rk, None)
            elif item is not None:
                self._unknown_retries.pop((item["id"], cid), None)
            if kind == "full":
                sample = self.seats.get(cid) or {}
                self.full_marks[cid] = (sample.get("empty"), sample.get("current"))
        if item is None:
            if outcome == "rejected" and kind == "already":
                self.registered_sync.read_now()
            self._emit_plan()
            return
        it = self.store.plan_item(item["id"]) or item
        if outcome == "verified":
            self._mark_held(it, cid)
        elif outcome == "unconfirmed":
            self.store.update_item(it["id"], state="unconfirmed",
                                   stop_reason="Có lệnh ghi chưa rõ kết quả; mục bị khóa tới khi đối soát xong.")
        elif outcome == "rejected":
            if kind == "over_credit":
                self.stop_item_structural(it["id"], attempt.get("reason") or "Vượt trần tín chỉ")
            elif kind == "already":
                self.registered_sync.read_now()
            elif absorbed or kind == "full" or retry_pending:
                pass
            elif kind in ("unknown", "fail_200", "conflict", "unauthorized") and rank is not None:
                self.store.update_option(it["id"], rank, stopped_reason=attempt.get("reason") or "Portal từ chối")
        self._emit_plan()

    def auto_writes_allowed(self) -> bool:
        return (bool(self.setting("auto_register_enabled")) and self.authenticated and self.session is not None
                and not self.startup_pending() and not (self.auth and self.auth.locked)
                and not self.portal.read_only)

    def class_credits(self, cls: dict, option: dict | None = None) -> float | None:
        cr = _num(cls.get("credits"))
        if cr is not None:
            return cr
        if option is not None:
            ocr = _num(option.get("credits"))
            if ocr is not None:
                return ocr
        key = self.semester_key()
        if key:
            for r in self.store.registered(key):
                if r["class_id"] == cls.get("class_id") or (cls.get("course_id") and r.get("course_id") == cls["course_id"]):
                    rcr = _num(r.get("credits"))
                    if rcr is not None:
                        return rcr
            return self._option_credits(cls.get("class_id") or "", cls.get("course_id"))
        return None

    def structural_reason(self, cls: dict, *, held: str | None = None, option: dict | None = None) -> str | None:
        raw = self.raw.get(cls["class_id"]) or cls.get("raw")
        if adapter.is_parent_or_child(raw):
            return f"Lớp {cls['class_id']} có lớp con thực hành/bài tập; đường tự động không gửi (Q4)."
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

    def stop_item_structural(self, item_id: str, reason: str) -> None:
        cur = self.store.plan_item(item_id)
        if not cur or cur["state"] != "waiting" or self.locks.busy_item(item_id):
            return
        self.store.update_item(item_id, state="stopped", stop_reason=reason)
        stops = self.store.get_setting("structural_stops", {}) or {}
        stops[item_id] = reason
        self.store.set_setting("structural_stops", stops)
        self._emit_plan()

    def reopen_structural_stops(self) -> None:
        stops = self.store.get_setting("structural_stops", {}) or {}
        if not stops:
            return
        for item_id in list(stops):
            it = self.store.plan_item(item_id)
            if it and it["state"] == "stopped" and it["stop_reason"] == stops[item_id]:
                self.store.update_item(item_id, state="waiting", stop_reason=None)
            stops.pop(item_id, None)
        self.store.set_setting("structural_stops", stops)
        self._emit_plan()

    def ineffective_count(self, item_id: str, class_id: str) -> int:
        row = self.store.query_one(
            "SELECT COUNT(*) AS n FROM attempts WHERE item_id=? AND class_id=? AND action='regist' AND reconciled=1"
            " AND outcome='rejected' AND reason LIKE 'Đối soát:%'", (item_id, class_id))
        return int(row["n"]) if row else 0

    def had_ineffective(self, item_id: str, class_id: str) -> bool:
        return self.ineffective_count(item_id, class_id) > 0

    def auto_precheck_ok(self, cls: dict) -> bool:
        try:
            res = self.check_exits_class(self.raw.get(cls["class_id"]) or cls.get("raw"))
        except Exception as e:
            log.warning("precheck_auto lỗi: %s", type(e).__name__)
            return False
        if not isinstance(res, dict):
            return False
        return not (res.get(adapter.F_CHK_FULL) or res.get(adapter.F_CHK_CONFLICT))
