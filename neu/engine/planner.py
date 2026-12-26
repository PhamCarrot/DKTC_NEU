from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from neu import adapter, schedule
from neu.engine import ApiError, _num
from neu.engine.settings import SettingsMixin
from neu.store import new_id

log = logging.getLogger("neu.runtime")

DEFAULT_SETTINGS = {
    "auto_register_enabled": False,
    "max_req_per_sec": 10,
    "gate_concurrency": 3,
    "precheck_auto": False,
    "sound_enabled": True,
    "browser_notify_enabled": True,
    "telegram_enabled": True,
    "telegram_chat_id": None,
    "discord_enabled": True,
}
VN_TZ = timezone(timedelta(hours=7))


def _parse_vn_datetime(value) -> tuple[str, float] | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=VN_TZ, second=0, microsecond=0)
            return dt.strftime("%Y-%m-%dT%H:%M"), dt.timestamp()
        except ValueError:
            pass
    return None


class PlannerMixin(SettingsMixin):
    def credits_used(self) -> float | None:
        snap = self.registered_sync.last
        if self.gate.turn_id() and (snap is None or not snap.valid or snap.context != self.registered_context()):
            return None
        rs = self.registered_sync_view()
        if not rs["valid"]:
            return None
        total = 0.0
        for r in self.store.registered(self.semester_key()):
            c = _num(r.get("credits"))
            if c is None:
                return None
            total += c
        return total

    def credit_schedule(self, key: str | None = None) -> dict | None:
        sem_key = key or self.semester_key()
        if not sem_key:
            return None
        all_sched = self.store.get_setting("credit_schedules", {})
        if not isinstance(all_sched, dict):
            return None
        entry = all_sched.get(sem_key)
        if not isinstance(entry, dict):
            return None
        p1 = _parse_vn_datetime(entry.get("round1_at"))
        p2 = _parse_vn_datetime(entry.get("round2_at"))
        if not p1 or not p2 or p2[1] <= p1[1]:
            return None
        return {"round1_at": p1[0], "round2_at": p2[0]}

    def effective_credit_cap(self, *, used: float | None = None, now: float | None = None) -> tuple[int, str]:
        if used is None:
            used = self.credits_used()
        if used is not None and used > 18:
            return 25, "registered_over_18"
        sched = self.credit_schedule()
        if sched:
            p2 = _parse_vn_datetime(sched["round2_at"])
            if p2 and (time.time() if now is None else now) >= p2[1]:
                return 25, "schedule_round2"
            return 18, "schedule_round1"
        return 18, "default"

    def set_credit_schedule(self, body: dict) -> dict:
        key = self.semester_key()
        if not key:
            raise ApiError(409, "setup_incomplete", "Chọn học kỳ trước khi đặt lịch tín chỉ.")
        p1 = _parse_vn_datetime((body or {}).get("round1_at"))
        p2 = _parse_vn_datetime((body or {}).get("round2_at"))
        if not p1 or not p2:
            raise ApiError(400, "invalid_credit_schedule",
                           "Mốc ngày giờ theo giờ Việt Nam chưa hợp lệ (YYYY-MM-DDTHH:MM).")
        if p2[1] <= p1[1]:
            raise ApiError(400, "invalid_credit_schedule",
                           "Mốc mở mức 25 tín chỉ phải sau mốc bắt đầu đăng ký.")
        all_sched = dict(self.store.get_setting("credit_schedules", {}) or {})
        all_sched[key] = {"round1_at": p1[0], "round2_at": p2[0]}
        self.store.set_setting("credit_schedules", all_sched)
        self._last_credit_cap = (key, self.effective_credit_cap()[0])
        self.reopen_structural_stops()
        credits = self.credits_view()
        self.publish("credits", credits)
        self._emit_plan()
        self.decider.kick()
        return {"credits": credits}

    def clear_credit_schedule(self) -> dict:
        key = self.semester_key()
        if not key:
            raise ApiError(409, "setup_incomplete", "Chọn học kỳ trước khi xóa lịch tín chỉ.")
        all_sched = dict(self.store.get_setting("credit_schedules", {}) or {})
        all_sched.pop(key, None)
        self.store.set_setting("credit_schedules", all_sched)
        self._last_credit_cap = (key, self.effective_credit_cap()[0])
        self.reopen_structural_stops()
        credits = self.credits_view()
        self.publish("credits", credits)
        self._emit_plan()
        self.decider.kick()
        return {"credits": credits}

    def check_credit_cap_transition(self) -> None:
        key = self.semester_key()
        cap, _ = self.effective_credit_cap()
        prev = self._last_credit_cap
        self._last_credit_cap = (key, cap)
        if prev is None or prev[0] != key:
            return
        if cap != prev[1]:
            if cap > prev[1]:
                self.reopen_structural_stops()
            self.publish("credits", self.credits_view())
            self._emit_plan()
            self.decider.kick()

    def credits_view(self) -> dict:
        used = self.credits_used()
        cap, cap_source = self.effective_credit_cap(used=used)
        seen, planned = set(), 0.0
        reg = self.store.registered(self.semester_key()) if self.semester_key() else []
        if used is not None:
            for r in reg:
                seen.add(r.get("course_id"))
                planned += _num(r.get("credits")) or 0
        for item in self.plan_view():
            p = item["options"][0] if item["options"] else None
            if p and p["course_id"] not in seen:
                seen.add(p["course_id"])
                planned += p.get("credits") or 0
        gate = self.gate.state(self.semester_key())["status"]
        return {"used": used, "cap": cap, "cap_source": cap_source, "schedule": self.credit_schedule(),
                "remaining": (cap - used) if used is not None else None,
                "planned_total": planned, "planned_exceeds_cap": planned > cap,
                "reserved_in_flight": self.reserved_credits(),
                "source": "registered" if used is not None else "unavailable",
                "reason": ("rows_live" if reg else "rows_live_empty") if used is not None else
                ("registration_closed" if gate == "closed" else "rows_unavailable"),
                "updated_at": self.registered_sync_view()["last_success_at"]}

    def reserved_credits(self) -> float:
        return self.reservations.total_credits()

    def _active_items(self) -> list[dict]:
        key = self.semester_key()
        return self.store.plan_items(key) if key else []

    def plan_view(self) -> list[dict]:
        key = self.semester_key()
        if not key:
            return []
        items = self.store.plan_items(key)
        class_cache: dict[tuple, dict | None] = {}

        def cls(o):
            k = (o["class_id"], o["regist_type"])
            if k not in class_cache:
                class_cache[k] = self.store.class_row(key, o["class_id"], o["regist_type"])
            return class_cache[k]

        reg_rows = self.store.registered(key)
        last = self._last_attempts([it["id"] for it in items])
        gate = self.gate_state()
        program_id = self.program_id()
        pending: dict[str, set[str]] = {}
        legacy_pending = set()
        for a in self.reconciler.pending():
            item_id = a["item_id"]
            if not item_id:
                continue
            if not a.get("program_id"):
                legacy_pending.add(item_id)
            elif a["turn_id"] and self.attempt_in_context(a, program_id, key):
                pending.setdefault(item_id, set()).add(str(a["turn_id"]))
        out = []
        for i, it in enumerate(items):
            options = []
            for o in it["options"]:
                c = cls(o) or {}
                cr = self.class_credits(c, option=o) if c else _num(o.get("credits"))
                cname = c.get("course_name") or (c.get("raw") or {}).get(adapter.F_CLASS_NAME)
                options.append({"rank": o["rank"], "class_id": o["class_id"], "course_id": o["course_id"],
                                "course_name": cname, "regist_type": o["regist_type"],
                                "credits": cr, "stopped_reason": o["stopped_reason"],
                                "conflicts": self._conflicts(i, it, o, c, items, cls, reg_rows)})
            pending_turns = sorted(pending.get(it["id"], ()))
            out.append({"id": it["id"], "semester_key": it["semester_key"], "position": i, "mode": it["mode"],
                        "upgrade_same": it["upgrade_same"], "upgrade_cross": it["upgrade_cross"],
                        "state": it["state"], "stop_reason": it["stop_reason"],
                        "held_class_id": it["held_class_id"], "held_rank": it["held_rank"],
                        "options": options, "last_attempt": last.get(it["id"]),
                        "pending_unconfirmed_turns": pending_turns,
                        "requires_attempt_resolution": it["id"] in legacy_pending,
                        "can_resolve_unconfirmed": it["state"] == "unconfirmed" and it["id"] not in legacy_pending and
                        (gate["status"] != "open" or str(gate["turn_id"]) not in pending_turns)})
        return out

    def _last_attempts(self, item_ids: list[str]) -> dict:
        if not item_ids:
            return {}
        marks = ",".join("?" * len(item_ids))
        rows = self.store.query(
            f"SELECT attempt_id, item_id, action, class_id, outcome, reason, fired_at, intent_at, turn_id FROM attempts"
            f" WHERE item_id IN ({marks}) ORDER BY intent_at DESC", tuple(item_ids))
        out = {}
        for r in rows:
            if r["item_id"] not in out:
                out[r["item_id"]] = {k: r[k] for k in ("attempt_id", "action", "class_id", "outcome", "reason", "fired_at", "turn_id")}
        return out

    def _conflicts(self, i, item, opt, c, items, cls, reg_rows) -> list[dict]:
        if not c or not c.get("parse_ok") or not (c.get("slots") or []):
            return []
        out = []
        for r in reg_rows:
            if r["class_id"] in (opt["class_id"], item["held_class_id"]) or not r.get("parse_ok") or not (r.get("slots") or []):
                continue
            weeks = schedule.overlap_weeks(c["slots"], r["slots"])
            if weeks:
                rc = self.store.class_row(self.semester_key(), r["class_id"]) or {}
                name = rc.get("course_name") or (r.get("raw") or {}).get(adapter.F_CLASS_NAME) or r["class_id"]
                out.append({"kind": "vs_registered", "with_class_id": r["class_id"], "with_course_name": name,
                            "overlap_weeks": weeks,
                            "label": f"Trùng lớp đã ĐK {name} ({schedule.format_weeks(weeks)})"})
        for j, other in enumerate(items):
            if j == i or not other["options"]:
                continue
            po = other["options"][0]
            pc = cls(po)
            if not pc or not pc.get("parse_ok") or po["class_id"] == opt["class_id"]:
                continue
            weeks = schedule.overlap_weeks(c["slots"], pc["slots"])
            if weeks:
                primary = opt["rank"] == 0
                out.append({"kind": "primary_vs_primary" if primary else "backup_vs_primary",
                            "with_item_id": other["id"], "with_position": j, "with_class_id": po["class_id"],
                            "with_course_name": pc.get("course_name"), "overlap_weeks": weeks,
                            "winner": "self" if i < j else "other",
                            "label": f"{'Trùng chính' if primary else 'DP trùng chính'} #{j + 1} {pc.get('course_name')}"
                                     f" ({schedule.format_weeks(weeks)}) · #{min(i, j) + 1} thắng"})
        return out

    def item_view(self, item_id: str) -> dict | None:
        return next((x for x in self.plan_view() if x["id"] == item_id), None)

    def _publish_plan(self) -> None:
        with self._emit_lock:
            self.publish("plan", {"items": self.plan_view()})

    def _emit_plan(self) -> None:
        with self._emit_lock:
            self.publish("plan", {"items": self.plan_view()})
            self.publish("credits", self.credits_view())

    def _option(self, ref: dict, prev_map: dict | None = None) -> dict:
        if not isinstance(ref, dict) or not isinstance(ref.get("class_id"), str):
            raise ApiError(400, "invalid_body", "Lựa chọn lớp cần mã lớp dạng chuỗi.")
        class_id = ref["class_id"].strip()
        rtype = ref.get("regist_type")
        if rtype is not None and not isinstance(rtype, str):
            raise ApiError(400, "invalid_body", "regist_type phải là chuỗi.")
        c = self.find_class(class_id, rtype) if class_id else None
        if not c and prev_map and class_id in prev_map:
            old = prev_map[class_id]
            return {"class_id": old["class_id"], "course_id": old["course_id"], "regist_type": old["regist_type"],
                    "credits": _num(old.get("credits"))}
        if not c:
            raise ApiError(404, "class_not_found", f"Không tìm thấy lớp {class_id} trong danh mục học kỳ đang soạn.")
        return {"class_id": c["class_id"], "course_id": c["course_id"], "regist_type": c["regist_type"],
                "credits": self.class_credits(c)}

    def _plan_changed(self) -> None:
        try:
            self.store.backup()
        except Exception as e:
            log.error("backup sau khi đổi kế hoạch lỗi: %s", e)
        self._emit_plan()

    @staticmethod
    def _backups(value) -> list:
        if not isinstance(value, list) or len(value) > 50:
            raise ApiError(400, "invalid_body", "backups phải là danh sách tối đa 50 lớp.")
        return value

    @staticmethod
    def _plan_flags(body: dict) -> dict:
        flags = {}
        if "mode" in body:
            if body["mode"] not in ("auto", "notify"):
                raise ApiError(400, "invalid_mode", "Chế độ phải là auto hoặc notify.")
            flags["mode"] = body["mode"]
        for key in ("upgrade_same", "upgrade_cross"):
            if key in body:
                if not isinstance(body[key], bool):
                    raise ApiError(400, "invalid_body", f"{key} phải là true/false.")
                flags[key] = body[key]
        return flags

    def add_item(self, body: dict) -> dict:
        key = self.semester_key()
        if not key:
            raise ApiError(409, "setup_incomplete", "Chọn học kỳ trước khi soạn lịch.")
        flags = self._plan_flags(body)
        refs = [{"class_id": body.get("class_id"), "regist_type": body.get("regist_type")}] + self._backups(body.get("backups", []))
        with self._settings_lock, self.lock:
            self._check_expected_auto(body)
            if key != self.semester_key():
                raise ApiError(409, "setup_incomplete", "Học kỳ vừa đổi. Hãy chọn lại lớp.")
            options = [self._option(r) for r in refs]
            self._check_unique(options, None)
            items = self._active_items()
            if len(items) >= 500:
                raise ApiError(400, "invalid_body", "Kế hoạch có tối đa 500 mục mỗi học kỳ.")
            reg = self.registered_ids()
            held = next((i for i, o in enumerate(options) if o["class_id"] in reg), None)
            item = {"id": new_id("item"), "semester_key": key, "position": len(items), **flags,
                    "state": "waiting" if held is None else ("done" if held == 0 else "held"),
                    "held_class_id": options[held]["class_id"] if held is not None else None, "held_rank": held}
            self.store.insert_plan_item(item, options)
        self._plan_changed()
        return self.item_view(item["id"])

    def _check_unique(self, options: list[dict], item_id: str | None) -> None:
        ids = [o["class_id"] for o in options]
        if len(set(ids)) != len(ids):
            raise ApiError(400, "duplicate_class", "Một lớp chỉ xuất hiện một lần trong mục.")
        for it in self._active_items():
            if it["id"] == item_id:
                continue
            for o in it["options"]:
                if o["class_id"] in ids:
                    raise ApiError(409, "class_in_other_item", f"Lớp {o['class_id']} đã nằm trong mục #{it['position'] + 1}.")

    def _get_item(self, item_id: str) -> dict:
        it = self.store.plan_item(item_id)
        if not it or it["semester_key"] != self.semester_key():
            raise ApiError(404, "item_not_found", "Không tìm thấy mục.")
        return it

    def item_locked(self, item_id: str) -> bool:
        return self.locks.busy_item(item_id) or item_id in self.decider.inflight_items()

    def patch_item(self, item_id: str, patch: dict) -> dict:
        flags = self._plan_flags(patch)
        with self._settings_lock, self.lock:
            self._check_expected_auto(patch)
            it = self._get_item(item_id)
            options = None
            if "append_backup" in patch:
                if "primary" in patch or "backups" in patch:
                    raise ApiError(400, "invalid_body", "Chỉ thêm dự phòng hoặc thay danh sách lớp trong một lần.")
                patch = {**patch, "backups": [*it["options"][1:], patch["append_backup"]]}
            if "primary" in patch or "backups" in patch:
                if "expected_options" in patch and patch["expected_options"] != [o["class_id"] for o in it["options"]]:
                    raise ApiError(409, "stale_options", "Danh sách lớp vừa đổi. Hãy kiểm tra lại thứ tự trước khi sửa.")
                if it["state"] == "unconfirmed" or self.item_locked(item_id):
                    raise ApiError(409, "item_locked", "Mục đang chờ đối soát, chưa sửa được lớp.")
                primary = patch.get("primary", it["options"][0])
                backups = self._backups(patch["backups"]) if "backups" in patch else it["options"][1:]
                prev = {o["class_id"]: o for o in it["options"]}
                options = [self._option(r, prev) for r in [primary, *backups]]
                self._check_unique(options, item_id)
                ids = [o["class_id"] for o in options]
                if it["held_class_id"] and it["held_class_id"] not in ids:
                    raise ApiError(409, "held_option_required",
                                   f"Mục đang giữ lớp {it['held_class_id']} trên portal; không bỏ lớp đó khỏi danh sách được.")
                for o in options:
                    old = prev.get(o["class_id"])
                    if old:
                        o["stopped_reason"] = old["stopped_reason"]
                        o["tried_after_unknown"] = old["tried_after_unknown"]
                if it["held_class_id"]:
                    rank = ids.index(it["held_class_id"])
                    flags["held_rank"] = rank
                    if it["state"] in ("held", "done"):
                        flags["state"] = "done" if rank == 0 else "held"
            self.store.update_item(item_id, options=options, **flags)
        self._plan_changed()
        return self.item_view(item_id)

    def delete_item(self, item_id: str) -> None:
        with self.lock:
            it = self._get_item(item_id)
            if it["state"] == "unconfirmed" or self.item_locked(item_id):
                raise ApiError(409, "item_locked", "Mục đang chờ đối soát, chưa gỡ được.")
            self.store.delete_item(item_id)
            for k in [x for x in self._unknown_retries if x[0] == item_id]:
                self._unknown_retries.pop(k, None)
            rest = [x["id"] for x in self._active_items()]
            self.store.reorder(self.semester_key(), rest)
        self._plan_changed()

    def resume_item(self, item_id: str) -> dict:
        with self.lock:
            it = self._get_item(item_id)
            if it["state"] not in ("stopped", "paused", "lost_seat"):
                raise ApiError(409, "not_resumable", "Chỉ tiếp tục được mục đang dừng, tạm dừng hoặc mất lớp.")
            for k in [x for x in self._unknown_retries if x[0] == item_id]:
                self._unknown_retries.pop(k, None)
            for o in it["options"]:
                if o["stopped_reason"] or o["tried_after_unknown"]:
                    self.store.update_option(item_id, o["rank"], stopped_reason=None, tried_after_unknown=False)
            reg = self.registered_ids()
            held = it["held_class_id"] if it["held_class_id"] in reg else None
            rank = next((o["rank"] for o in it["options"] if o["class_id"] == held), None)
            self.store.update_item(item_id, state="waiting" if held is None else ("done" if rank == 0 else "held"),
                                   stop_reason=None, held_class_id=held, held_rank=rank)
        self._plan_changed()
        return self.item_view(item_id)

    def reorder(self, item_ids: list[str]) -> None:
        if not isinstance(item_ids, list) or len(item_ids) > 500 or not all(isinstance(i, str) for i in item_ids):
            raise ApiError(400, "invalid_order", "item_ids phải là danh sách tối đa 500 mã mục.")
        with self.lock:
            current = [x["id"] for x in self._active_items()]
            if sorted(current) != sorted(item_ids or []):
                raise ApiError(400, "invalid_order", "Danh sách thứ tự phải gồm đúng các mục của lịch chính.")
            self.store.reorder(self.semester_key(), list(item_ids))
        self._plan_changed()

    def other_semester_counts(self) -> list[dict]:
        key = self.semester_key()
        rows = self.store.query("SELECT semester_key, COUNT(*) AS n FROM plan_items GROUP BY semester_key")
        return [{"semester_key": r["semester_key"], "item_count": r["n"]} for r in rows if r["semester_key"] != key]
