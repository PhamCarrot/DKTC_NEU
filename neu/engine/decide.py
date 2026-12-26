from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from neu import schedule
from neu.engine.eligibility import class_details
from neu.mutations import normalize_course_key
from neu.store import new_id

log = logging.getLogger("neu.decide")


class Decider:
    def __init__(self, rt):
        self.rt = rt
        self._event = threading.Event()
        self._stop = threading.Event()
        self._inflight: dict[str, str] = {}
        self._precheck_cooldowns: dict[str, float] = {}
        self._blocked_until: dict[str, float] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="auto-write")
        self._thread = threading.Thread(target=self._run, name="decider", daemon=True)
        self.sent = 0

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._event.set()
        self._thread.join()
        self._pool.shutdown(wait=True, cancel_futures=True)

    def kick(self) -> None:
        self._event.set()

    def inflight_items(self) -> set[str]:
        with self._lock:
            return set(self._inflight)

    def _run(self) -> None:
        while not self._stop.is_set():
            self._event.wait(1.0)
            self._event.clear()
            if self._stop.is_set():
                return
            try:
                self.evaluate()
            except Exception:
                log.exception("bộ quyết định lỗi")

    def evaluate(self) -> None:
        rt = self.rt
        if not rt.auto_writes_allowed():
            return
        allowed, _reason = rt.gate.allows("regist", rt.semester_key())
        if allowed and (not rt.burst_ready() or rt.credits_used() is None):
            return
        burst = rt.gate_burst_active()
        probe = rt.probe_state()
        active_this_pass = self.inflight_items()
        items = rt.store.plan_items(rt.semester_key())
        if probe["active"]:
            eligible = []
            for item in items:
                if item["mode"] == "auto" and item["state"] == "waiting":
                    pick = self.choose(item, burst=burst)
                    if pick and "cls" in pick:
                        eligible.append(item["id"])
            if probe["target_item_id"] not in eligible:
                probe = rt.retarget_probe(probe["target_item_id"], eligible[0] if eligible else None)
        concurrency = int(rt.setting("gate_concurrency"))
        pending_courses = {normalize_course_key(a.get("course_id"), a.get("class_id"))
                           for a in rt.reconciler.pending() if a.get("semester_key") == rt.semester_key()}
        with self._lock:
            now = time.monotonic()
            self._blocked_until = {item_id: until for item_id, until in self._blocked_until.items() if until > now}
        for idx, it in enumerate(items):
            if it["mode"] == "auto" and it["state"] == "held" and allowed:
                self._maybe_upgrade(it, concurrency, items[:idx], active_this_pass)
                continue
            if it["mode"] != "auto" or it["state"] != "waiting":
                continue
            with self._lock:
                if it["id"] in self._inflight or len(self._inflight) >= concurrency:
                    continue
                if it["id"] in self._blocked_until:
                    continue
            if rt.locks.busy_item(it["id"]):
                continue
            it = rt.store.plan_item(it["id"])
            if not it or it["mode"] != "auto" or it["state"] != "waiting" or it["id"] in self.inflight_items():
                continue
            if probe["active"] and it["id"] != probe["target_item_id"]:
                continue
            pick = self.choose(it, burst=burst)
            if pick is None:
                continue
            if "stop" in pick:
                rt.stop_item_structural(it["id"], pick["stop"], recheck=True)
                continue
            if pick.get("exhausted"):
                self._stop_exhausted(it["id"])
                continue
            if not allowed:
                continue
            if self._blocked_by_upper(items[:idx], pick, active_this_pass):
                continue
            cls = pick["cls"]
            if normalize_course_key(cls["course_id"], cls["class_id"]) in pending_courses:
                continue
            used = rt.credits_used()
            cap, _ = rt.effective_credit_cap(used=used)
            if not rt.locks.try_acquire("decider-probe", item_id=it["id"], courses=[cls["course_id"]]):
                continue
            rt.locks.release("decider-probe")
            if probe["active"] and not rt.probe_may_send(it["id"]):
                continue
            attempt_id = new_id("att")
            why = rt.reservations.try_reserve(attempt_id, course=cls["course_id"], credits=pick["credits"],
                                              slots=cls["slots"], parse_ok=bool(cls["parse_ok"]), used=used, cap=cap,
                                              item_id=it["id"])
            if why:
                continue
            with self._lock:
                self._inflight[it["id"]] = attempt_id
            active_this_pass.add(it["id"])
            future = self._pool.submit(self._send, it, pick, attempt_id)
            future.add_done_callback(lambda task, item_id=it["id"], aid=attempt_id: self._release_cancelled(task, item_id, aid))

    def _release_cancelled(self, task, item_id: str, attempt_id: str) -> None:
        if task.cancelled():
            self.rt.reservations.release(attempt_id)
            with self._lock:
                self._inflight.pop(item_id, None)

    def _maybe_upgrade(self, it: dict, concurrency: int, upper: list[dict], active_this_pass: set[str]) -> None:
        rt = self.rt
        if rt.swaps.locked():
            return
        with self._lock:
            if it["id"] in self._inflight or len(self._inflight) >= concurrency:
                return
        if rt.locks.busy_item(it["id"]):
            return
        cand = rt.swaps.upgrade_candidate(it)
        if cand is None or self._blocked_by_upper(upper, {"cls": cand[1]}, active_this_pass):
            return
        with self._lock:
            self._inflight[it["id"]] = "upgrade"
        active_this_pass.add(it["id"])
        self._pool.submit(self._upgrade, it, cand)

    def _upgrade(self, it: dict, cand) -> None:
        rt = self.rt
        held, target, kind = cand
        rank = next(o["rank"] for o in it["options"] if o["class_id"] == target["class_id"])

        def authorize():
            cur = rt.store.plan_item(it["id"])
            if (not rt.auto_writes_allowed() or not cur or cur["mode"] != "auto" or cur["state"] != "held"
                    or cur["held_class_id"] != held["class_id"] or not cur["upgrade_" + kind]
                    or cur["semester_key"] != rt.semester_key() or rt.swaps.locked()):
                raise rt.Blocked("Mục không còn cho phép tự đổi về lớp ưu tiên.")
            if cur["held_rank"] is None or rank >= cur["held_rank"] or not any(
                o["class_id"] == target["class_id"] and o["regist_type"] == target["regist_type"]
                and o["rank"] == rank and not o["stopped_reason"] for o in cur["options"]
            ):
                raise rt.Blocked("Lớp đích không còn là lựa chọn nâng hạng hợp lệ.")

        try:
            authorize()
            rt.swaps.run_upgrade(it, *cand, authorize=authorize)
        except rt.Blocked:
            pass
        except Exception:
            log.exception("đổi về lớp chính lỗi")
        finally:
            with self._lock:
                self._inflight.pop(it["id"], None)

    def _blocked_by_upper(self, upper: list[dict], pick: dict, active_this_pass: set[str]) -> bool:
        rt = self.rt
        cls = pick["cls"]
        cls_empty = bool(cls.get("parse_ok")) and not (cls.get("slots") or [])
        key = normalize_course_key(cls["course_id"])
        busy = active_this_pass | self.inflight_items()
        for up in upper:
            if not (up["id"] in busy or up["state"] == "unconfirmed" or rt.locks.busy_item(up["id"])):
                continue
            for o in up["options"]:
                if normalize_course_key(o["course_id"]) == key:
                    return True
                if cls_empty:
                    continue
                oc = rt.find_class(o["class_id"], o["regist_type"])
                if not oc:
                    return True
                if oc.get("parse_ok") and not (oc.get("slots") or []):
                    continue
                if not oc.get("parse_ok") or not cls.get("parse_ok"):
                    return True
                if schedule.overlap_weeks(cls["slots"], oc["slots"]):
                    return True
        return False

    def sample_fresh(self, sample: dict | None) -> bool:
        if not sample or sample.get("updated_at") is None:
            return False
        rt = self.rt
        interval = (rt.watch.actual_interval if rt.watch else None) or rt.loop_config["watch_interval"]
        return time.time() - sample["updated_at"] <= 2 * interval + 0.25

    def choose(self, it: dict, *, burst: bool = False) -> dict | None:
        rt = self.rt
        unknown_rank = min((o["rank"] for o in it["options"] if o["stopped_reason"]), default=None)
        first_reason, has_viable = None, False
        for o in it["options"]:
            if o["stopped_reason"]:
                continue
            if unknown_rank is not None and o["rank"] > unknown_rank and o["tried_after_unknown"]:
                continue
            if rt.gate.disabled_type_flag(o["regist_type"]):
                has_viable = True
                continue
            with rt.lock:
                cls = rt.find_class(o["class_id"], o["regist_type"])
                if not cls or not cls.get("raw"):
                    has_viable = True
                    continue
                reason = rt.structural_reason(cls, held=it["held_class_id"], option=o)
                if reason:
                    first_reason = first_reason or reason
                    continue
                has_viable = True
                retry = rt._unknown_retries.get((it["id"], o["class_id"]))
                sample = rt.seats.get(o["class_id"])
                mark = rt.full_marks.get(o["class_id"])
                credits = rt.class_credits(cls, option=o)
            if retry and time.time() < retry["next_at"]:
                return None
            with self._lock:
                if self._precheck_cooldowns.get(o["class_id"], 0) > time.monotonic():
                    continue
                self._precheck_cooldowns.pop(o["class_id"], None)
            fresh = self.sample_fresh(sample)
            if burst:
                if not sample or time.time() - (sample.get("updated_at") or 0) > rt.loop_config["closed_refresh"] + 5:
                    continue
                if fresh and (sample["empty"] is not None and sample["empty"] <= 0):
                    continue
            elif not fresh or not sample["empty"] or sample["empty"] <= 0:
                continue
            if mark is not None and mark == (sample.get("empty"), sample.get("current")):
                continue
            return {"opt": o, "rank": o["rank"], "cls": cls, "raw": cls["raw"],
                    "credits": credits,
                    "after_unknown": unknown_rank is not None and o["rank"] > unknown_rank}
        if self._options_exhausted(it["options"]):
            return {"exhausted": True}
        return {"stop": first_reason} if first_reason and not has_viable else None

    def _stop_exhausted(self, item_id: str) -> None:
        rt = self.rt
        with rt.lock:
            item = rt.store.plan_item(item_id)
            if not item or item["state"] != "waiting" or item["mode"] != "auto" or rt.locks.busy_item(item_id):
                return
            if not self._options_exhausted(item["options"]):
                return
            rt.store.update_item(item_id, state="stopped",
                                 stop_reason="Đã hết lựa chọn có thể gửi. Bấm Tiếp tục canh để thử lại.")
        rt._emit_plan()

    @staticmethod
    def _options_exhausted(options: list[dict]) -> bool:
        first_stopped = min((o["rank"] for o in options if o["stopped_reason"]), default=None)
        return first_stopped is not None and all(
            o["stopped_reason"] or o["rank"] > first_stopped and o["tried_after_unknown"] for o in options
        )

    def _send(self, it: dict, pick: dict, attempt_id: str) -> None:
        rt = self.rt
        cls = pick["cls"]
        retry_later = False
        try:
            trigger = "retry" if rt.had_ineffective(it["id"], cls["class_id"]) else ("gate" if rt.gate_burst_active() else "seat")

            def authorize():
                if not rt.setting("auto_register_enabled"):
                    raise rt.Blocked("Công tắc Tự đăng ký vừa tắt.")
                cur = rt.store.plan_item(it["id"])
                if not cur or cur["mode"] != "auto" or cur["state"] != "waiting":
                    raise rt.Blocked("Mục không còn ở trạng thái chờ tự động.")
                if not rt.auto_writes_allowed() or cur["semester_key"] != rt.semester_key():
                    raise rt.Blocked("Phiên hiện tại không cho phép tự đăng ký.")
                probe = rt.probe_state()
                if probe["active"] and probe["target_item_id"] != cur["id"]:
                    raise rt.Blocked("Chỉ mục thăm dò được gửi khi cổng có dấu hiệu mở giả.")
                selected = self.choose(cur, burst=rt.gate_burst_active())
                if not selected or selected.get("opt", {}).get("class_id") != cls["class_id"] or (
                    selected["opt"]["regist_type"] != cls["regist_type"]
                ):
                    raise rt.Blocked("Lớp đích không còn là lựa chọn tự động đủ điều kiện.")
                used = rt.credits_used()
                cap, _ = rt.effective_credit_cap(used=used)
                current = selected["cls"]
                if class_details(current) != class_details(cls) or selected["credits"] != pick["credits"]:
                    raise rt.Blocked("Thông tin lớp vừa đổi. Cần chọn và giữ chỗ lại.")
                blocked = rt.reservations.check(course=current["course_id"], credits=selected["credits"],
                                                slots=current["slots"], parse_ok=bool(current["parse_ok"]),
                                                used=used, cap=cap, ignore=attempt_id)
                if blocked:
                    raise rt.Blocked(blocked)

            if rt.setting("precheck_auto"):
                sample = rt.seat_signature(cls["class_id"])
                status = rt.auto_precheck_status(cls)
                if status != "ok":
                    cid = cls["class_id"]
                    if status == "full":
                        rt.mark_class_full(cid, sample)
                    else:
                        with self._lock:
                            self._precheck_cooldowns[cid] = time.monotonic() + 2.5
                        retry_later = True
                    rt.reservations.release(attempt_id)
                    return
            attempt = rt.executor.run(
                action="regist", objs=[pick["raw"]],
                target={"class_id": cls["class_id"], "course_id": cls["course_id"], "regist_type": cls["regist_type"]},
                item_id=it["id"], trigger=trigger, courses=[cls["course_id"]], authorize=authorize,
                attempt_id=attempt_id)
            cur = rt.store.plan_item(it["id"])
            if attempt.get("fired_at"):
                self.sent += 1
            retry_later = attempt["outcome"] == "blocked"
            if retry_later:
                with self._lock:
                    self._blocked_until[it["id"]] = time.monotonic() + 1.0
            rt.after_write(attempt, cur, None, after_unknown=bool(attempt.get("fired_at") and pick["after_unknown"]))
        except Exception:
            log.exception("gửi tự động lỗi")
            rt.reservations.release(attempt_id)
        finally:
            with self._lock:
                self._inflight.pop(it["id"], None)
            if not retry_later:
                self.kick()
