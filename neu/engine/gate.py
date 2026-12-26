from __future__ import annotations

import logging
import threading
import time

from neu import adapter
from neu.auth import AuthLocked, AuthRejected
from neu.engine import ApiError
from neu.engine.budget import PRIO_QUOTA
from neu.portal import PortalAmbiguous, PortalNotSent

log = logging.getLogger("neu.gate")

QUOTA_INTERVAL = 1.0
REGISTERED_INTERVAL = 30.0
def _sanitize_evidence_payload(payload: dict | None) -> dict | None:
    if not isinstance(payload, dict):
        return None
    keys = ("IdDot", "YearStudy", "TermID", "RegistAble", "IsInsert", "IsDelete", "IsTranfer", "isChanDSSVDK")
    return {k: v for k in keys if (v := payload.get(k)) is not None
            and (isinstance(v, (int, bool)) or isinstance(v, str) and len(v) <= 20
                 and all(c in "0123456789-HKhk" for c in v))}


class GateMixin:
    BURST_SECONDS = 30.0
    FALSE_OPEN_MAX = 30

    def poll_quota(self) -> dict:
        context = self.read_context()
        session, program, semester, _generation = context
        if session is None or not program:
            return self.gate_state()
        fault = None
        try:
            r = session.read("GET", adapter.EP_QUOTA, params={"StudyProgramID": program}, priority=PRIO_QUOTA)
            payload = r.data if r.status == 200 and r.json_ok and isinstance(r.data, dict) else None
            error = None if payload is not None or r.status == 204 else (
                f"HTTP {r.status}" + ("" if r.json_ok else " (không phải JSON)"))
            observation = {"http_status": r.status, "payload": payload, "error": error}
        except (PortalNotSent, PortalAmbiguous, AuthLocked, AuthRejected, RuntimeError) as e:
            fault = e
            observation = {"http_status": None, "error": type(e).__name__}

        with self.lock:
            if self._stopping.is_set() or context != self.read_context():
                return self.gate_state()
            obs = self.gate.observe(**observation, plan_semester=semester,
                                    has_unconfirmed=bool(self.reconciler.pending()))
            if isinstance(fault, (PortalNotSent, PortalAmbiguous)):
                self._check_circuit()
            elif fault is not None:
                self._on_runtime_auth_failure(fault)
            self.store.record_sync("quota", ok=self.gate.last_kind in ("live", "empty"), http_status=self.gate.last_http,
                                   error=self.gate.last_error, semester_key=semester)
            self.on_quota(obs)
            return self.gate_state()

    def on_quota(self, obs: dict) -> None:
        if obs.get("changed"):
            gate = self.gate_state()
            self.publish("gate", gate)
            self.store.record_evidence("quota_transition", {"from": obs.get("previous"), "to": obs["status"],
                                                            "http_status": self.gate.last_http,
                                                            "payload": _sanitize_evidence_payload(self.gate.payload()),
                                                            "error": self.gate.last_error})
            if obs["status"] == "semester_mismatch":
                self.raise_alert("gate-semester-mismatch", severity="critical", kind="semester_mismatch",
                                 title="Quota thuộc học kỳ khác học kỳ đang soạn", message=gate["reason"],
                                 action_hint="gate_ack", dismissible=False)
            elif obs.get("previous") == "semester_mismatch":
                self.try_clear_alert("gate-semester-mismatch")
            with self._burst_lock:
                definite_before = self._last_definite_gate
                if obs["status"] != "unknown":
                    self._last_definite_gate = obs["status"]
                if obs["status"] == "open" and definite_before != "open":
                    self.burst = self._new_burst(active=True)
            if definite_before == "open" and obs["status"] not in ("open", "unknown"):
                self.on_gate_left_open()
            if obs["status"] == "open" and definite_before != "open":
                self.notifier.notify("gate_open", "Cổng đăng ký mở", gate["reason"])
                if self.watch:
                    self.watch.wake()
                if self.gate_loop:
                    self.gate_loop.request_sync()
                if definite_before in ("closed", "not_open_yet") and not any(t["class_count"] for t in self.catalog_types()):
                    self.refresh_catalog_background()
        elif obs.get("flags_changed") and not obs.get("turn_rollover"):
            self.publish("gate", self.gate_state())
        if obs.get("turn_rollover"):
            ro = obs["turn_rollover"]
            self.full_marks.clear()
            self._unknown_retries.clear()
            gate = self.gate_state()
            self.publish("gate", gate)
            self.store.record_evidence("quota_transition", {"from": obs.get("previous"), "to": obs["status"],
                                                            "turn_rollover": ro, "http_status": self.gate.last_http,
                                                            "payload": _sanitize_evidence_payload(self.gate.payload()),
                                                            "error": self.gate.last_error})
            self.notifier.notify("turn_changed", f"Chuyển sang đợt mới {ro['from_turn']} → {ro['to_turn']}",
                                 gate["reason"])
            if obs["status"] == "open":
                with self._burst_lock:
                    self._last_definite_gate = "open"
                    self.burst = self._new_burst(active=True)
                if self.watch:
                    self.watch.wake()
                if self.gate_loop:
                    self.gate_loop.request_sync()
        if obs.get("latched_now"):
            gate = self.gate_state()
            self.raise_alert("gate-turn-changed", severity="critical", kind="turn_changed",
                             title="Đợt đăng ký đổi khi cổng đang mở", message=gate["reason"],
                             action_hint="gate_ack", dismissible=False)
            self.notifier.notify("turn_changed", "Đợt đăng ký đổi, bot khóa lệnh tự động", gate["reason"],
                                 severity="critical")
        if (obs.get("changed") or obs.get("turn_rollover")) and any(
                item["state"] == "unconfirmed" for item in self._active_items()):
            self._publish_plan()

    @staticmethod
    def _new_burst(active: bool) -> dict:
        return {"active": active, "opened_at": time.time() if active else None, "baseline_done": not active,
                "success_seen": False,
                "probe": {"active": False, "attempts": 0, "max_attempts": 30, "target_item_id": None,
                          "last_message": None, "last_sent_at": 0.0}}

    def registered_context(self) -> tuple:
        return self.gate.turn_id(), self.program_id(), self.semester_key()

    def _gate_baseline(self) -> None:
        burst = self.burst
        snap = self.registered_sync.read_now()
        with self.lock, self._burst_lock:
            if (self.burst is not burst or not snap.valid or snap.context != self.registered_context()
                    or self.gate_state()["status"] != "open"):
                return
            self.burst["baseline_done"] = True
        self.decider.kick()

    def on_gate_left_open(self) -> None:
        self.full_marks.clear()
        self._unknown_retries.clear()
        with self._burst_lock:
            self.burst = self._new_burst(active=False)
        self.publish("gate", self.gate_state())

    def gate_burst_active(self) -> bool:
        with self._burst_lock:
            b = self.burst
            if b["active"] and time.time() - (b["opened_at"] or 0) > self.BURST_SECONDS and not b["probe"]["active"]:
                b["active"] = False
            return b["active"]

    def burst_ready(self) -> bool:
        with self._burst_lock:
            if self._last_definite_gate != "open":
                return False
            return self.burst["baseline_done"]

    def probe_state(self) -> dict:
        with self._burst_lock:
            return dict(self.burst["probe"])

    def retarget_probe(self, previous: str | None, target: str | None) -> dict:
        with self._burst_lock:
            probe = self.burst["probe"]
            changed = probe["active"] and probe["target_item_id"] == previous
            if changed:
                probe.update(active=target is not None, target_item_id=target, last_sent_at=0.0)
            result = dict(probe)
        if changed:
            self.publish("gate", self.gate_state())
        return result

    def probe_may_send(self, item_id: str) -> bool:
        with self._burst_lock:
            pr = self.burst["probe"]
            if not pr["active"]:
                return True
            if item_id != pr["target_item_id"] or time.time() - pr["last_sent_at"] < 1.0:
                return False
            pr["last_sent_at"] = time.time()
            return True

    def false_open_view(self) -> dict:
        pr = self.probe_state() if hasattr(self, "burst") else self._new_burst(False)["probe"]
        return {k: pr[k] for k in ("active", "attempts", "max_attempts", "target_item_id", "last_message")}

    def _false_open_handle(self, attempt: dict, kind: str | None) -> bool:
        if attempt.get("trigger") not in ("gate", "seat", "retry") or attempt.get("action") != "regist":
            return False
        outcome = attempt["outcome"]
        absorbed = exhausted = changed = False
        with self._burst_lock:
            b = self.burst
            pr = b["probe"]
            if outcome == "verified" or (outcome == "rejected" and kind in ("full", "over_credit", "already", "conflict")):
                b["success_seen"] = True
                changed = pr["active"]
                pr["active"] = False
            elif outcome == "rejected" and kind in ("unknown", "fail_200") and not b["success_seen"]:
                absorbed = changed = True
                if not pr["active"]:
                    waiting = [it for it in self._active_items() if it["mode"] == "auto"
                               and (it["state"] == "waiting" or it["id"] == attempt.get("item_id"))]
                    pr.update({"active": True, "attempts": 0, "last_sent_at": time.time(),
                               "target_item_id": waiting[0]["id"] if waiting else attempt.get("item_id")})
                    b["active"] = True
                elif attempt.get("item_id") == pr["target_item_id"]:
                    pr["attempts"] += 1
                pr["last_message"] = attempt.get("reason")
                if pr["attempts"] >= pr["max_attempts"]:
                    pr["active"] = False
                    b["active"] = False
                    exhausted = True
            message = pr["last_message"]
        if exhausted:
            self._false_open_exhausted(message)
        if changed:
            self.publish("gate", self.gate_state())
        return absorbed

    def _false_open_exhausted(self, message: str | None) -> None:
        reason = (f"Chống \"mở giả\": {self.FALSE_OPEN_MAX} lần thử mục đầu danh sách đều bị từ chối bằng thông điệp"
                  f" lạ ({message}). Bot dừng tự gửi; kiểm tra portal rồi bấm Tiếp tục canh.")
        for it in self._active_items():
            if it["mode"] == "auto" and it["state"] == "waiting":
                self.store.update_item(it["id"], state="stopped", stop_reason=reason)
        self.raise_alert("false-open-exhausted", severity="critical", kind="false_open",
                         title="Cổng báo mở nhưng portal từ chối mọi lệnh", message=reason, action_hint="dismiss")
        self.notifier.notify("bot_error", "Chống mở giả: dừng tự gửi sau 30 lần", message or "", severity="critical")
        self._emit_plan()

    def gate_state(self) -> dict:
        st = self.gate.state(self.semester_key())
        st["false_open_probe"] = self.false_open_view()
        return st

    def gate_acknowledge(self) -> dict:
        status = self.gate_state()["status"]
        if status == "semester_mismatch":
            q = self.gate.payload() or {}
            year, term = q.get(adapter.F_QUOTA_YEAR), q.get(adapter.F_QUOTA_TERM)
            if not year or not term:
                raise ApiError(409, "nothing_to_acknowledge", "Không có học kỳ nào của quota để chuyển sang.")
            with self.lock:
                self.store.set_setting("semester", {"year_study": str(year), "term_id": str(term)})
                self._reset_plan_samples()
        elif status != "turn_changed":
            raise ApiError(409, "nothing_to_acknowledge", "Cổng không ở trạng thái cần xác nhận.")
        self.gate.acknowledge(self.semester_key())
        for alert in self.alerts():
            if alert["kind"] in ("turn_changed", "semester_mismatch"):
                self.clear_alert(alert["id"])
        if status == "semester_mismatch" and self.authenticated and self.program_id():
            self.refresh_catalog()
        self.on_gate_acknowledged()
        self.publish("gate", self.gate_state())
        self._emit_plan()
        return {"ok": True}

    def on_gate_acknowledged(self) -> None:
        pass


class GateLoop:
    def __init__(self, rt, *, quota_interval: float = QUOTA_INTERVAL, registered_interval: float = REGISTERED_INTERVAL):
        self.rt = rt
        self.quota_interval = quota_interval
        self.registered_interval = registered_interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="gate-loop", daemon=True)
        self._sync_busy = threading.Event()
        self._sync_thread = threading.Thread(target=self._run_sync, name="registered-loop", daemon=True)
        self._last_sync = 0.0

    def start(self) -> None:
        self._thread.start()
        self._sync_thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()
        self._sync_busy.set()
        self._sync_thread.join()

    def request_sync(self) -> None:
        self._last_sync = 0.0

    def _run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self._tick()
            except Exception:
                log.exception("vòng cổng lỗi")
            self._stop.wait(max(0.05, self.quota_interval - (time.monotonic() - started)))

    def _run_sync(self) -> None:
        while not self._stop.is_set():
            self._sync_busy.wait()
            if self._stop.is_set():
                return
            try:
                self.rt._gate_baseline()
            except Exception:
                log.exception("vòng đọc lớp đã đăng ký lỗi")
            finally:
                self._sync_busy.clear()

    def _tick(self) -> None:
        rt = self.rt
        rt.check_credit_cap_transition()
        rt._check_circuit()
        if not rt.can_poll():
            return
        state = rt.poll_quota()
        if state["status"] != "open":
            return
        if not self._sync_busy.is_set() and (
                not rt.burst_ready() or not rt.registered_sync_view()["valid"]
                or time.monotonic() - self._last_sync >= self.registered_interval):
            self._last_sync = time.monotonic()
            self._sync_busy.set()
        rt.reconcile_tick()
