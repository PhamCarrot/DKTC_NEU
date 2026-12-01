from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from neu import schedule
from neu.mutations import normalize_course_key
from neu.store import new_id

log = logging.getLogger("neu.decide")


class Decider:
    def __init__(self, rt):
        self.rt = rt
        self._event = threading.Event()
        self._stop = threading.Event()
        self._inflight: dict[str, str] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="auto-write")
        self._thread = threading.Thread(target=self._run, name="decider", daemon=True)
        self.sent = 0

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._event.set()
        self._thread.join(5)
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
        if allowed and not rt.burst_ready():
            return
        burst = rt.gate_burst_active()
        probe = rt.probe_state()
        items = rt.store.plan_items(rt.semester_key())
        concurrency = int(rt.setting("gate_concurrency"))
        for idx, it in enumerate(items):
            if it["mode"] == "auto" and it["state"] == "held" and allowed:
                self._maybe_upgrade(it, concurrency)
                continue
            if it["mode"] != "auto" or it["state"] != "waiting":
                continue
            with self._lock:
                if it["id"] in self._inflight or len(self._inflight) >= concurrency:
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
                rt.stop_item_structural(it["id"], pick["stop"])
                continue
            if not allowed:
                continue
            if self._blocked_by_upper(items[:idx], pick):
                continue
            cls = pick["cls"]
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
            self._pool.submit(self._send, it, pick, attempt_id)

    def _maybe_upgrade(self, it: dict, concurrency: int) -> None:
        rt = self.rt
        if rt.swaps.locked():
            return
        with self._lock:
            if it["id"] in self._inflight or len(self._inflight) >= concurrency:
                return
        if rt.locks.busy_item(it["id"]):
            return
        cand = rt.swaps.upgrade_candidate(it)
        if cand is None:
            return
        with self._lock:
            self._inflight[it["id"]] = "upgrade"
        self._pool.submit(self._upgrade, it, cand)

    def _upgrade(self, it: dict, cand) -> None:
        try:
            cur = self.rt.store.plan_item(it["id"])
            if cur and cur["state"] == "held" and self.rt.setting("auto_register_enabled"):
                self.rt.swaps.run_upgrade(cur, *cand)
        except Exception:
            log.exception("đổi về lớp chính lỗi")
        finally:
            with self._lock:
                self._inflight.pop(it["id"], None)
            self.kick()

    def _blocked_by_upper(self, upper: list[dict], pick: dict) -> bool:
        rt = self.rt
        cls = pick["cls"]
        cls_empty = bool(cls.get("parse_ok")) and not (cls.get("slots") or [])
        key = normalize_course_key(cls["course_id"])
        busy = self.inflight_items()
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
        for o in it["options"]:
            if o["stopped_reason"]:
                continue
            if unknown_rank is not None and o["rank"] > unknown_rank and o["tried_after_unknown"]:
                continue
            retry = rt._unknown_retries.get((it["id"], o["class_id"]))
            if retry and time.time() < retry["next_at"]:
                return None
            sample = rt.seats.get(o["class_id"])
            fresh = self.sample_fresh(sample)
            if burst:
                if not sample or time.time() - (sample.get("updated_at") or 0) > rt.loop_config["closed_refresh"] + 5:
                    continue
                if fresh and (sample["empty"] is not None and sample["empty"] <= 0):
                    continue
            elif not fresh or not sample["empty"] or sample["empty"] <= 0:
                continue
            mark = rt.full_marks.get(o["class_id"])
            if mark is not None:
                if mark == (sample.get("empty"), sample.get("current")):
                    continue
                rt.full_marks.pop(o["class_id"], None)
            cls = rt.find_class(o["class_id"], o["regist_type"])
            raw = (rt.raw.get(o["class_id"]) or (cls.get("raw") if cls else None))
            if not cls or not raw:
                continue
            reason = rt.structural_reason(cls, held=it["held_class_id"], option=o)
            if reason:
                return {"stop": reason}
            return {"opt": o, "rank": o["rank"], "cls": cls, "raw": raw,
                    "credits": rt.class_credits(cls, option=o),
                    "after_unknown": unknown_rank is not None and o["rank"] > unknown_rank}
        return None

    def _send(self, it: dict, pick: dict, attempt_id: str) -> None:
        rt = self.rt
        cls, rank = pick["cls"], pick["rank"]
        try:
            if pick["after_unknown"]:
                rt.store.update_option(it["id"], rank, tried_after_unknown=True)
            trigger = "retry" if rt.had_ineffective(it["id"], cls["class_id"]) else ("gate" if rt.gate_burst_active() else "seat")

            def authorize():
                if not rt.setting("auto_register_enabled"):
                    raise rt.Blocked("Công tắc Tự đăng ký vừa tắt.")
                cur = rt.store.plan_item(it["id"])
                if not cur or cur["mode"] != "auto" or cur["state"] != "waiting":
                    raise rt.Blocked("Mục không còn ở trạng thái chờ tự động.")
                if not rt.auto_writes_allowed():
                    raise rt.Blocked("Đang đối soát lệnh chưa rõ kết quả sau khởi động.")

            if rt.setting("precheck_auto") and not rt.auto_precheck_ok(cls):
                rt.reservations.release(attempt_id)
                return
            attempt = rt.executor.run(
                action="regist", objs=[pick["raw"]],
                target={"class_id": cls["class_id"], "course_id": cls["course_id"], "regist_type": cls["regist_type"]},
                item_id=it["id"], trigger=trigger, courses=[cls["course_id"]], authorize=authorize,
                attempt_id=attempt_id)
            self.sent += 1 if attempt.get("fired_at") else 0
            rt.after_write(attempt, rt.store.plan_item(it["id"]), rank)
        except Exception:
            log.exception("gửi tự động lỗi")
            rt.reservations.release(attempt_id)
        finally:
            with self._lock:
                self._inflight.pop(it["id"], None)
            self.kick()
