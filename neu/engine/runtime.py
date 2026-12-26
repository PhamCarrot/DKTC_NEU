from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from neu import adapter
from neu.auth import AuthLocked, AuthRejected, SingleFlightAuth
from neu.engine import ApiError
from neu.engine.actions import ActionsMixin
from neu.engine.budget import RequestBudget
from neu.engine.catalog import CatalogMixin
from neu.engine.decide import Decider
from neu.engine.execute import Blocked, WriteExecutor
from neu.engine.reconcile import ReconcileMixin, Reconciler
from neu.engine.gate import GateLoop, GateMixin
from neu.engine.planner import DEFAULT_SETTINGS, PlannerMixin
from neu.engine.swap import SwapRunner
from neu.engine.sync import RegisteredSync
from neu.engine.watch import WatchLoop
from neu.engine.session import SessionMixin
from neu.mutations import ReservationBook, WriteLocks
from neu.notify.browser import EventBus
from neu.notify.hub import Notifier
from neu.portal import READ_ONLY_REASON, PortalClient, PortalSession
from neu.secrets import KeyringSecretStore, MemorySecretStore
from neu.semester import GateTracker, plan_semester_key
from neu.statefiles import clear_alert, load_alerts, record_alert
from neu.store import Store

log = logging.getLogger("neu.runtime")

class Runtime(SessionMixin, GateMixin, CatalogMixin, PlannerMixin, ReconcileMixin, ActionsMixin):
    Blocked = Blocked

    def __init__(self, data_dir: Path | str, *, api_base: str = adapter.PORTAL_API_BASE, secrets=None,
                 transport=None, portal_timeout: float = 10.0, budget: RequestBudget | None = None,
                 telegram_transport=None, discord_transport=None, watch_interval: float = 1.0,
                 closed_refresh: float = 30.0, quota_interval: float = 1.0, registered_interval: float = 30.0,
                 readback_window: float = 2.0, read_only: bool = False):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.alerts_path = self.data_dir / "_alerts.json"
        self.bus = EventBus()
        self.lock = threading.RLock()
        self._emit_lock = threading.RLock()
        self._settings_lock = threading.Lock()
        self.store = Store(self.data_dir, on_corrupt=self._on_db_corrupt)
        default_profile = Path(__file__).resolve().parents[2] / "data"
        self.secrets = secrets if secrets is not None else KeyringSecretStore(
            profile_dir=self.data_dir, migrate_legacy=self.data_dir.resolve() == default_profile.resolve())
        self.budget = budget or RequestBudget(hard_cap=self.setting("max_req_per_sec"))
        self.api_base = api_base
        self.portal = PortalClient(api_base, self.budget, timeout=portal_timeout, transport=transport,
                                   read_only=read_only)
        self.gate = GateTracker()
        self.auth: SingleFlightAuth | None = None
        self.session: PortalSession | None = None
        self.authenticated = False
        self.study_programs: list[dict] = self.store.get_setting("study_programs", [])
        self.password_storage = "memory" if isinstance(self.secrets, MemorySecretStore) else "keyring"
        self.seats: dict[str, dict] = {}
        self._stopping = threading.Event()
        self._threads: list[threading.Thread] = []
        self.raw: dict[str, dict] = {}
        self.locks = WriteLocks()
        self.reservations = ReservationBook()
        self.executor = WriteExecutor(self, readback_window=readback_window)
        self.reconciler = Reconciler(self, window=readback_window)
        self.registered_sync = RegisteredSync(self)
        self.notifier = Notifier(setting=self.setting, secrets=self.secrets, telegram=telegram_transport,
                                 discord=discord_transport)
        self.loop_config = {"watch_interval": watch_interval, "closed_refresh": closed_refresh,
                            "quota_interval": quota_interval, "registered_interval": registered_interval}
        self.watch: WatchLoop | None = None
        self.gate_loop: GateLoop | None = None
        self._loops_lock = threading.Lock()
        self._login_lock = threading.Lock()
        self._login_candidate: SingleFlightAuth | None = None
        self._context_generation = 0
        self._year_terms: dict | None = None
        self._prechecks: dict[tuple[str, str], tuple[float, dict, tuple]] = {}
        self._expected_removals: set[str] = set()
        self.full_marks: dict[str, tuple] = {}
        self._unknown_retries: dict[tuple[str, str], dict] = {}
        self._missing_reg_checked: set[tuple[str, str]] = set()
        self._last_credit_cap: tuple[str | None, int] | None = None
        self.burst = self._new_burst(active=False)
        self._burst_lock = threading.RLock()
        self._last_definite_gate: str | None = None
        self._reconcile_thread: threading.Thread | None = None
        self._catalog_thread: threading.Thread | None = None
        self._missing_reg_thread: threading.Thread | None = None
        self._catalog_lock = threading.RLock()
        self._circuit_alerted = False
        self.decider = Decider(self)
        self.swaps = SwapRunner(self)
        self._decider_started = False
        self._startup_ids: set[str] = set()
        self._recover_intents()

    def setting(self, key: str):
        return self.store.get_setting(key, DEFAULT_SETTINGS.get(key))

    def semester(self) -> dict | None:
        sem = self.store.get_setting("semester")
        if not sem:
            return None
        return {"year_study": sem["year_study"], "term_id": sem["term_id"],
                "semester_key": plan_semester_key(sem["year_study"], sem["term_id"]), "source": "user_selected"}

    def semester_key(self) -> str | None:
        sem = self.semester()
        return sem["semester_key"] if sem else None

    def program_id(self) -> str | None:
        return self.store.get_setting("study_program_id")

    def publish(self, event: str, data) -> None:
        self.bus.publish(event, data)

    def _require_session(self) -> PortalSession:
        if not self.authenticated or self.session is None:
            raise ApiError(401, "not_authenticated", "Chưa đăng nhập portal.")
        return self.session

    def raise_alert(self, alert_id: str, *, severity: str, kind: str, title: str, message: str,
                    item_id: str | None = None, attempt_id: str | None = None, action_hint: str = "dismiss",
                    dismissible: bool = True) -> dict | None:
        try:
            rec = record_alert(alert_id, severity, message, {"kind": kind, "title": title, "item_id": item_id,
                                                             "attempt_id": attempt_id, "action_hint": action_hint, "dismissible": dismissible},
                               path=self.alerts_path)
        except OSError as error:
            log.warning("Không lưu được cảnh báo: %s", type(error).__name__)
            return None
        if rec:
            self.publish("alert", {"op": "upsert", "alert": self._alert_view(rec), "id": alert_id})
        return rec

    @staticmethod
    def _alert_view(a: dict) -> dict:
        d = a.get("details") or {}
        return {"id": a["id"], "severity": a.get("severity"), "kind": d.get("kind", "other"),
                "title": d.get("title") or a.get("message"), "message": a.get("message"),
                "ts": a.get("updated_at") or a.get("ts"), "item_id": d.get("item_id"), "attempt_id": d.get("attempt_id"),
                "action_hint": d.get("action_hint", "dismiss"), "dismissible": d.get("dismissible", True)}

    def alerts(self) -> list[dict]:
        return [self._alert_view(a) for a in reversed(load_alerts(self.alerts_path))]

    def dismiss_alert(self, alert_id: str) -> None:
        current = {a["id"]: a for a in self.alerts()}
        alert = current.get(alert_id)
        if alert is None:
            raise ApiError(404, "not_found", "Không tìm thấy cảnh báo.")
        if not alert["dismissible"]:
            raise ApiError(409, "not_dismissible", "Cảnh báo này tự gỡ khi sự cố được xử lý.")
        if alert["kind"] == "db_corrupt":
            self.store.unfreeze_backups()
        self.clear_alert(alert_id)

    def clear_alert(self, alert_id: str) -> None:
        clear_alert(alert_id, path=self.alerts_path)
        self.publish("alert", {"op": "delete", "alert": None, "id": alert_id})

    def try_clear_alert(self, alert_id: str) -> None:
        try:
            self.clear_alert(alert_id)
        except OSError as error:
            log.warning("Không xóa được cảnh báo: %s", type(error).__name__)

    def _on_db_corrupt(self, info: dict, publish: bool = True) -> None:
        if not hasattr(self, "bus"):
            return
        self.raise_alert(
            "db-corrupt", severity="critical", kind="db_corrupt", title="Cơ sở dữ liệu hỏng đã được cách ly",
            message=(f"File dữ liệu không qua quick_check ({info['problem']}). Đã chuyển sang {info['moved_to']} và "
                     "tạo DB mới. Hai bản backup đang đóng băng; bấm Đã xử lý khi đã khôi phục hoặc chấp nhận DB mới."),
            action_hint="dismiss")

    def capabilities(self) -> dict:
        m_locked = self.portal.destructive_manual_locked
        a_locked = self.portal.destructive_auto_locked
        read_only = self.portal.read_only
        reason = (READ_ONLY_REASON if read_only
                  else adapter.DESTRUCTIVE_MANUAL_LOCK_REASON if m_locked
                  else adapter.DESTRUCTIVE_AUTO_LOCK_REASON if a_locked else None)
        return {"read_only": read_only, "register_enabled": not read_only, "drop_enabled": not (m_locked or read_only),
                "transfer_enabled": not (m_locked or read_only), "auto_upgrade_enabled": not (a_locked or read_only),
                "lock_reason": reason}

    def health_view(self) -> dict:
        b = self.budget.snapshot()
        if self.auth and self.auth.locked:
            status = "auth_locked"
        elif b["circuit_open"]:
            status = "circuit_open"
        elif self.gate.state(self.semester_key())["status"] != "open":
            status = "idle_closed"
        elif self.budget.throttled():
            status = "throttled"
        else:
            status = "watching"
        return {"status": status, "target_interval_s": self.loop_config["watch_interval"],
                "actual_interval_s": self.watch.actual_interval if self.watch else None, **{
                    k: b[k] for k in ("req_per_sec", "dynamic_cap_rps", "hard_cap_rps", "in_flight", "max_in_flight",
                                      "p50_ms", "backoff_until", "consecutive_403", "last_error")},
                "watched_courses": self.watch.watched if self.watch else len(self.watch_targets()),
                "quota_checked_at": self.gate.last_observed_at}

    def attempts_view(self, **filters) -> list[dict]:
        rows = self.store.attempts(**filters)
        return [self.attempt_view(a) for a in rows]

    def attempt_view(self, a: dict) -> dict:
        out = {k: a.get(k) for k in ("attempt_id", "parent_attempt_id", "item_id", "class_id", "course_id",
                                     "regist_type", "action", "trigger", "intent_at", "fired_at", "outcome",
                                     "outcome_at", "reconciled", "reason", "http_status", "latency_ms", "turn_id",
                                     "semester_key", "program_id")}
        out["reconciled"] = bool(out["reconciled"])
        out["can_resolve_unconfirmed"] = (out["outcome"] == "unconfirmed" and not out["reconciled"]
                                           and not self.attempt_turn_active(a, self.gate_state()))
        c = self.find_class(a["class_id"]) if a.get("class_id") else None
        out["course_name"] = c.get("course_name") if c else None
        return out

    def snapshot(self) -> dict:
        last_event_id = self.bus.current_id()
        return {
            "server_time": time.time(),
            "last_event_id": last_event_id,
            "session": self.session_view(),
            "semester": self.semester(),
            "capabilities": self.capabilities(),
            "gate": self.gate_state(),
            "health": self.health_view(),
            "credits": self.credits_view(),
            "registered_sync": self.registered_sync_view(),
            "settings": self.settings_view(),
            "catalog_types": self.catalog_types(),
            "plan": self.plan_view(),
            "plan_other_semesters": self.other_semester_counts(),
            "registered": self.registered_view(),
            "alerts": self.alerts(),
            "recent_attempts": self.attempts_view(limit=20),
        }

    def start(self) -> None:
        with self.lock:
            if self._stopping.is_set():
                return
            t = threading.Thread(target=self.restore_session, name="restore-session", daemon=True)
            self._threads.append(t)
            t.start()

    def stop_loops(self) -> None:
        with self._loops_lock:
            watch, gate = self.watch, self.gate_loop
            self.watch = self.gate_loop = None
            decider = self.decider if self._decider_started else None
            if decider:
                self._decider_started = False
                self.decider = Decider(self)
        for loop in (watch, gate, decider):
            if loop:
                loop.stop()

    def begin_stop(self) -> None:
        with self.lock:
            self._stopping.set()
            self.budget.close()
            self.bus.close()

    def close(self) -> None:
        self.begin_stop()
        for thread in self._threads:
            thread.join()
        self.stop_loops()
        if self._reconcile_thread is not None:
            self._reconcile_thread.join()
        if self._catalog_thread is not None:
            self._catalog_thread.join()
        if self._missing_reg_thread is not None:
            self._missing_reg_thread.join()
        self.notifier.stop()
        self.portal.close()
        self.store.close()

    def _check_circuit(self) -> None:
        if self.budget.circuit_open and not self._circuit_alerted:
            self._circuit_alerted = True
            self.raise_alert("bot-circuit-open", severity="critical", kind="circuit_open",
                             title="Ngắt mạch: portal trả 403 ba lần liên tiếp",
                             message="Bot dừng canh để không bị khóa. Kiểm tra portal trên trình duyệt rồi bấm Thử lại.",
                             action_hint="bot_retry", dismissible=False)
            self.notifier.notify("bot_error", "Bot ngắt mạch sau 3 lần HTTP 403", severity="critical")
            self.publish("health", self.health_view())

    def _on_runtime_auth_failure(self, e: Exception) -> None:
        if isinstance(e, AuthRejected) and e.locked or isinstance(e, AuthLocked):
            if not any(a["kind"] == "auth_locked" for a in self.alerts()):
                self._auth_locked_alert(e if isinstance(e, AuthRejected) else AuthRejected(401, str(e), 3, True))
                self.notifier.notify("bot_error", "Bot không đăng nhập lại được", str(e), severity="critical")
            self.publish("health", self.health_view())

    def test_notify(self) -> dict:
        return {"results": self.notifier.test()}
