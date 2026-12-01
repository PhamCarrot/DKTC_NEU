from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from neu import adapter, schedule
from neu.engine import ApiError, _num
from neu.store import new_id

log = logging.getLogger("neu.runtime")

TELEGRAM_TOKEN_KEY = "telegram-bot-token"
DISCORD_WEBHOOK_KEY = "discord-webhook-url"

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
SETTING_RULES = {
    "auto_register_enabled": ("bool", None),
    "max_req_per_sec": ("int", (1, 10)),
    "gate_concurrency": ("int", (1, 6)),
    "precheck_auto": ("bool", None),
    "sound_enabled": ("bool", None),
    "browser_notify_enabled": ("bool", None),
    "telegram_enabled": ("bool", None),
    "discord_enabled": ("bool", None),
}
VN_TZ = timezone(timedelta(hours=7))


def _parse_vn_datetime(value) -> tuple[str, float] | None:
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=VN_TZ)
            return dt.strftime("%Y-%m-%dT%H:%M"), dt.timestamp()
        except ValueError:
            pass
    return None


class PlannerMixin:
    def credits_used(self) -> float | None:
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
            out.append({"id": it["id"], "semester_key": it["semester_key"], "position": i, "mode": it["mode"],
                        "upgrade_same": it["upgrade_same"], "upgrade_cross": it["upgrade_cross"],
                        "state": it["state"], "stop_reason": it["stop_reason"],
                        "held_class_id": it["held_class_id"], "held_rank": it["held_rank"],
                        "options": options, "last_attempt": last.get(it["id"])})
        return out

    def _last_attempts(self, item_ids: list[str]) -> dict:
        if not item_ids:
            return {}
        marks = ",".join("?" * len(item_ids))
        rows = self.store.query(
            f"SELECT attempt_id, item_id, action, class_id, outcome, reason, fired_at, intent_at FROM attempts"
            f" WHERE item_id IN ({marks}) ORDER BY intent_at DESC", tuple(item_ids))
        out = {}
        for r in rows:
            if r["item_id"] not in out:
                out[r["item_id"]] = {k: r[k] for k in ("attempt_id", "action", "class_id", "outcome", "reason", "fired_at")}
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
        class_id = str((ref or {}).get("class_id") or "").strip()
        rtype = (ref or {}).get("regist_type")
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

    def add_item(self, body: dict) -> dict:
        key = self.semester_key()
        if not key:
            raise ApiError(409, "setup_incomplete", "Chọn học kỳ trước khi soạn lịch.")
        refs = [{"class_id": body.get("class_id"), "regist_type": body.get("regist_type")}] + list(body.get("backups") or [])
        options = [self._option(r) for r in refs]
        self._check_unique(options, None)
        mode = body.get("mode", "auto")
        if mode not in ("auto", "notify"):
            raise ApiError(400, "invalid_mode", "Chế độ phải là auto hoặc notify.")
        with self.lock:
            items = self._active_items()
            reg = self.registered_ids()
            held = next((i for i, o in enumerate(options) if o["class_id"] in reg), None)
            item = {"id": new_id("item"), "semester_key": key, "position": len(items), "mode": mode,
                    "upgrade_same": bool(body.get("upgrade_same", True)),
                    "upgrade_cross": bool(body.get("upgrade_cross", True)),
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
        return self.locks.busy_item(item_id)

    def patch_item(self, item_id: str, patch: dict) -> dict:
        with self.lock:
            it = self._get_item(item_id)
            if "primary" in patch or "backups" in patch:
                if it["state"] == "unconfirmed" or self.item_locked(item_id):
                    raise ApiError(409, "item_locked", "Mục đang chờ đối soát, chưa sửa được lớp.")
                primary = patch.get("primary") or {"class_id": it["options"][0]["class_id"],
                                                   "regist_type": it["options"][0]["regist_type"]}
                backups = patch.get("backups")
                if backups is None:
                    backups = [{"class_id": o["class_id"], "regist_type": o["regist_type"]} for o in it["options"][1:]]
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
                self.store.replace_options(item_id, options)
                if it["held_class_id"]:
                    rank = ids.index(it["held_class_id"])
                    fields = {"held_rank": rank}
                    if it["state"] in ("held", "done"):
                        fields["state"] = "done" if rank == 0 else "held"
                    self.store.update_item(item_id, **fields)
            flags = {}
            if "mode" in patch:
                if patch["mode"] not in ("auto", "notify"):
                    raise ApiError(400, "invalid_mode", "Chế độ phải là auto hoặc notify.")
                flags["mode"] = patch["mode"]
            for k in ("upgrade_same", "upgrade_cross"):
                if k in patch:
                    flags[k] = bool(patch[k])
            if flags:
                self.store.update_item(item_id, **flags)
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

    def settings_view(self) -> dict:
        def has(key):
            try:
                return bool(self.secrets.get(key))
            except Exception:
                return False
        chat = self.setting("telegram_chat_id")
        return {
            "auto_register_enabled": bool(self.setting("auto_register_enabled")),
            "max_req_per_sec": int(self.setting("max_req_per_sec")),
            "gate_concurrency": int(self.setting("gate_concurrency")),
            "precheck_auto": bool(self.setting("precheck_auto")),
            "sound_enabled": bool(self.setting("sound_enabled")),
            "browser_notify_enabled": bool(self.setting("browser_notify_enabled")),
            "telegram": {"enabled": bool(self.setting("telegram_enabled")) and has(TELEGRAM_TOKEN_KEY),
                         "configured": has(TELEGRAM_TOKEN_KEY),
                         "chat_id_masked": ("***" + str(chat)[-4:]) if chat else None},
            "discord": {"enabled": bool(self.setting("discord_enabled")) and has(DISCORD_WEBHOOK_KEY),
                        "configured": has(DISCORD_WEBHOOK_KEY)},
        }

    def patch_settings(self, patch: dict) -> dict:
        if not isinstance(patch, dict) or not patch:
            raise ApiError(400, "invalid_setting", "Không có cài đặt nào để đổi.")
        updates, secrets = {}, {}
        for k, v in patch.items():
            if k in SETTING_RULES:
                kind, bounds = SETTING_RULES[k]
                if kind == "bool":
                    if not isinstance(v, bool):
                        raise ApiError(400, "invalid_setting", f"{k} phải là true/false.")
                else:
                    if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
                        raise ApiError(400, "invalid_setting", f"{k} phải là số nguyên.")
                    if not bounds[0] <= int(v) <= bounds[1]:
                        raise ApiError(400, "invalid_setting", f"{k} phải trong khoảng {bounds[0]}–{bounds[1]}.")
                    v = int(v)
                updates[k] = v
            elif k in ("telegram_bot_token", "discord_webhook_url"):
                if v is not None and (not isinstance(v, str) or not v.strip()):
                    raise ApiError(400, "invalid_setting", f"{k} không hợp lệ.")
                secrets[k] = v.strip() if v else None
            elif k == "telegram_chat_id":
                if v is not None and not str(v).strip().lstrip("-").isdigit():
                    raise ApiError(400, "invalid_setting", "Chat ID Telegram phải là số.")
                updates[k] = str(v).strip() if v is not None else None
            else:
                raise ApiError(400, "invalid_setting", f"Cài đặt không hỗ trợ: {k}.")
        key_of = {"telegram_bot_token": TELEGRAM_TOKEN_KEY, "discord_webhook_url": DISCORD_WEBHOOK_KEY}
        for k, v in secrets.items():
            try:
                if v is None:
                    self.secrets.delete(key_of[k])
                else:
                    self.secrets.set(key_of[k], v)
            except Exception as e:
                raise ApiError(500, "secret_store_failed", f"Không lưu được vào Windows Credential Manager ({type(e).__name__}).") from e
        for k, v in updates.items():
            self.store.set_setting(k, v)
        if "max_req_per_sec" in updates:
            self.budget.set_hard_cap(updates["max_req_per_sec"])
        self.on_settings_changed(updates)
        self.publish("credits", self.credits_view())
        return self.settings_view()

    def on_settings_changed(self, updates: dict) -> None:
        self.decider.kick()
