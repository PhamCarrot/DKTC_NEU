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
from neu.engine.execute import Blocked, ReconcileMixin, Reconciler, WriteExecutor
from neu.engine.gate import GateLoop, GateMixin
from neu.engine.planner import DEFAULT_SETTINGS, DISCORD_WEBHOOK_KEY, TELEGRAM_TOKEN_KEY, PlannerMixin
from neu.engine.swap import SwapRunner
from neu.engine.sync import RegisteredSync
from neu.engine.watch import WatchLoop
from neu.mutations import ReservationBook, WriteLocks
from neu.notify.browser import EventBus
from neu.notify.hub import Notifier
from neu.portal import READ_ONLY_REASON, PortalClient, PortalError, PortalSession
from neu.secrets import KeyringSecretStore, MemorySecretStore
from neu.semester import GateTracker, plan_semester_key
from neu.statefiles import clear_alert, load_alerts, record_alert
from neu.store import Store

log = logging.getLogger("neu.runtime")

PASSWORD_KEY = "portal-password"


class Runtime(GateMixin, CatalogMixin, PlannerMixin, ReconcileMixin, ActionsMixin):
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
        self.store = Store(self.data_dir, on_corrupt=self._on_db_corrupt)
        self.secrets = secrets if secrets is not None else KeyringSecretStore()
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
        self._prechecks: dict[str, tuple[float, dict]] = {}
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
        self._catalog_lock = threading.RLock()
        self._circuit_alerted = False
        self.decider = Decider(self)
        self.swaps = SwapRunner(self)
        self._decider_started = False
        self._startup_ids: set[str] = set()
        self._recover_intents()
        if self.store.corruption:
            self._on_db_corrupt(self.store.corruption, publish=False)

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
                    item_id: str | None = None, action_hint: str = "dismiss", dismissible: bool = True) -> dict | None:
        rec = record_alert(alert_id, severity, message, {"kind": kind, "title": title, "item_id": item_id,
                                                         "action_hint": action_hint, "dismissible": dismissible},
                           path=self.alerts_path)
        if rec:
            self.publish("alert", {"op": "upsert", "alert": self._alert_view(rec), "id": alert_id})
        return rec

    @staticmethod
    def _alert_view(a: dict) -> dict:
        d = a.get("details") or {}
        return {"id": a["id"], "severity": a.get("severity"), "kind": d.get("kind", "other"),
                "title": d.get("title") or a.get("message"), "message": a.get("message"),
                "ts": a.get("updated_at") or a.get("ts"), "item_id": d.get("item_id"),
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

    def _on_db_corrupt(self, info: dict, publish: bool = True) -> None:
        if not hasattr(self, "bus"):
            return
        self.raise_alert(
            "db-corrupt", severity="critical", kind="db_corrupt", title="Cơ sở dữ liệu hỏng đã được cách ly",
            message=(f"File dữ liệu không qua quick_check ({info['problem']}). Đã chuyển sang {info['moved_to']} và "
                     "tạo DB mới. Hai bản backup đang đóng băng; bấm Đã xử lý khi đã khôi phục hoặc chấp nhận DB mới."),
            action_hint="dismiss")

    def session_view(self) -> dict:
        auth = self.auth
        programs = [{"id": p["id"], "name": p["name"]} for p in self.study_programs]
        active = self.program_id()
        if active and programs and active not in {p["id"] for p in programs}:
            active = None
        return {
            "authenticated": self.authenticated,
            "username": self.store.get_setting("username"),
            "full_name": self.store.get_setting("full_name"),
            "active_study_program_id": active,
            "study_programs": programs,
            "auth_locked": bool(auth and auth.locked),
            "auth_failed_attempts": auth.failures if auth else 0,
            "auth_error": auth.last_error if auth else None,
            "password_storage": self.password_storage,
        }

    def login(self, username: str, password: str, study_program_id: str | None = None, *,
              background_catalog: bool = False) -> dict:
        username = str(username or "").strip()
        if not username or not password:
            raise ApiError(400, "missing_fields", "Vui lòng nhập đầy đủ tài khoản và mật khẩu.")
        with self.lock:
            if self.auth is None:
                self.auth = SingleFlightAuth(self.portal.api_base, username, password)
            elif self.auth.username != username:
                self.auth.username = username
                self.auth.invalidate()
            self.auth.set_password(password)
            self.auth.invalidate()
            session = PortalSession(self.portal, self.auth)
        try:
            session.token()
        except AuthLocked as e:
            raise ApiError(423, "auth_locked", str(e) or "Đăng nhập đang bị ngắt mạch.",
                           {"auth_failed_attempts": self.auth.failures}) from e
        except AuthRejected as e:
            if e.locked:
                self._auth_locked_alert(e)
                raise ApiError(423, "auth_locked", "Sai mật khẩu 3 lần liên tiếp. Đăng nhập bị ngắt mạch để portal"
                               " không khóa tài khoản.", {"auth_failed_attempts": e.failures}) from e
            raise ApiError(401, "invalid_credentials", f"Sai tài khoản hoặc mật khẩu (lần {e.failures}/3).",
                           {"auth_failed_attempts": e.failures}) from e
        except (PortalError, RuntimeError) as e:
            raise ApiError(502, "portal_unreachable", f"Không đăng nhập được portal: {e}") from e
        with self.lock:
            self.session = session
            self.authenticated = True
        data = self.auth.login_data
        self.store.set_setting("username", username)
        self.store.set_setting("full_name", data.get("FullName"))
        self.store.set_setting("login_id", data.get("Id"))
        try:
            self.secrets.set(PASSWORD_KEY, password)
            self.password_storage = "memory" if isinstance(self.secrets, MemorySecretStore) else "keyring"
        except Exception as e:
            log.warning("không lưu được mật khẩu vào Credential Manager: %s", type(e).__name__)
            self.password_storage = "memory"
        for alert in self.alerts():
            if alert["kind"] == "auth_locked":
                self.clear_alert(alert["id"])
        self._load_programs(study_program_id)
        self.poll_quota()
        if self.semester() and self.program_id():
            if background_catalog:
                self.refresh_catalog_background()
            else:
                self.refresh_catalog()
        self.on_logged_in()
        return self.session_view()

    def on_logged_in(self) -> None:
        self.start_loops()

    def start_loops(self) -> None:
        with self._loops_lock:
            if self.watch is None:
                self.watch = WatchLoop(self, target_interval=self.loop_config["watch_interval"],
                                       closed_refresh=self.loop_config["closed_refresh"])
                self.watch.start()
            if self.gate_loop is None:
                self.gate_loop = GateLoop(self, quota_interval=self.loop_config["quota_interval"],
                                          registered_interval=self.loop_config["registered_interval"])
                self.gate_loop.start()
            if not self._decider_started:
                self._decider_started = True
                self.decider.start()

    def can_poll(self) -> bool:
        return (self.authenticated and self.session is not None and bool(self.program_id())
                and bool(self.semester_key()) and not self.budget.circuit_open
                and not (self.auth and self.auth.locked) and not self._stopping.is_set())

    def restore_session(self) -> bool:
        username = self.store.get_setting("username")
        try:
            password = self.secrets.get(PASSWORD_KEY) if username else None
        except Exception as e:
            log.warning("không đọc được mật khẩu đã lưu: %s", type(e).__name__)
            password = None
        if not username or not password:
            return False
        try:
            self.login(username, password)
            return True
        except ApiError as e:
            log.warning("khôi phục phiên thất bại: %s", e)
            return False

    def _auth_locked_alert(self, e: AuthRejected) -> None:
        self.raise_alert("alert-auth-locked", severity="critical", kind="auth_locked",
                         title="Đăng nhập bị ngắt mạch sau 3 lần bị từ chối",
                         message=f"Portal từ chối mật khẩu {e.failures} lần liên tiếp ({e}). Bot ngừng thử để portal"
                                 " không khóa tài khoản. Đăng nhập lại khi đã chắc mật khẩu đúng.",
                         action_hint="relogin", dismissible=False)

    def unlock_auth(self) -> dict:
        if self.auth:
            self.auth.unlock()
        return self.session_view()

    def logout(self) -> dict:
        self.stop_loops()
        with self.lock:
            self.authenticated = False
            self.session = None
            if self.auth:
                self.auth.invalidate()
        try:
            self.secrets.delete(PASSWORD_KEY)
        except Exception as e:
            log.warning("không xóa được mật khẩu đã lưu: %s", type(e).__name__)
        return self.session_view()

    def _load_programs(self, wanted: str | None) -> None:
        session = self._require_session()
        try:
            r = session.read("GET", adapter.EP_STUDY_PROGRAM_REGIST)
            rows = r.data if r.status == 200 and r.json_ok and isinstance(r.data, list) else None
        except PortalError as e:
            log.warning("không đọc được chương trình học: %s", e)
            rows = None
        if rows is not None:
            self.study_programs = [{"id": str(x.get("StudyProgramID")), "name": x.get("StudyProgramName") or ""}
                                   for x in rows if isinstance(x, dict) and x.get("StudyProgramID")]
            self.store.set_setting("study_programs", self.study_programs)
        ids = [p["id"] for p in self.study_programs]
        if wanted and wanted in ids:
            self.store.set_setting("study_program_id", wanted)
        elif len(ids) == 1:
            self.store.set_setting("study_program_id", ids[0])
        elif self.program_id() not in ids:
            self.store.delete_setting("study_program_id")

    def set_program(self, program_id: str) -> dict:
        self._require_session()
        if program_id not in {p["id"] for p in self.study_programs}:
            raise ApiError(400, "invalid_program", "Chương trình học không thuộc tài khoản này.")
        self.store.set_setting("study_program_id", program_id)
        self.poll_quota()
        if self.semester():
            self.refresh_catalog()
        return self.session_view()

    def semesters(self) -> dict:
        cached = self.store.get_setting("year_terms")
        if self.authenticated:
            try:
                r = self._require_session().read("GET", adapter.EP_YEAR_TERM)
                if r.status == 200 and r.json_ok and isinstance(r.data, dict):
                    cached = {"years": [str(y) for y in r.data.get("YearStudys") or []],
                              "terms": [str(t) for t in r.data.get("TermIDs") or []]}
                    self.store.set_setting("year_terms", cached)
            except PortalError as e:
                log.warning("không đọc được danh sách học kỳ: %s", e)
        cached = cached or {"years": [], "terms": []}
        return {"years": cached["years"], "terms": [{"id": t, "name": term_name(t)} for t in cached["terms"]],
                "current": self.semester()}

    def set_semester(self, year_study: str, term_id: str) -> dict:
        if not year_study or not term_id:
            raise ApiError(400, "missing_fields", "Chọn năm học và kỳ.")
        if self.gate_state()["status"] == "open":
            raise ApiError(409, "gate_open", "Không thể đổi học kỳ đang soạn khi cổng đăng ký đang mở.")
        self.store.set_setting("semester", {"year_study": str(year_study), "term_id": str(term_id)})
        self.seats.clear()
        self._unknown_retries.clear()
        self.full_marks.clear()
        self._missing_reg_checked.clear()
        self._last_credit_cap = (self.semester_key(), self.effective_credit_cap()[0])
        self.publish("gate", self.gate_state())
        if self.authenticated and self.program_id():
            self.refresh_catalog()
        self._publish_plan()
        return self.semester()

    def capabilities(self) -> dict:
        m_locked = self.portal.destructive_manual_locked
        a_locked = self.portal.destructive_auto_locked
        read_only = self.portal.read_only
        reason = (READ_ONLY_REASON if read_only
                  else adapter.DESTRUCTIVE_MANUAL_LOCK_REASON if m_locked
                  else adapter.DESTRUCTIVE_AUTO_LOCK_REASON if a_locked else None)
        return {"register_enabled": not read_only, "drop_enabled": not (m_locked or read_only),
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
                "watched_courses": self.watch.watched if self.watch else len(self.watch_targets())}

    def attempts_view(self, **filters) -> list[dict]:
        rows = self.store.attempts(**filters)
        return [self.attempt_view(a) for a in rows]

    def attempt_view(self, a: dict) -> dict:
        out = {k: a.get(k) for k in ("attempt_id", "parent_attempt_id", "item_id", "class_id", "course_id",
                                     "regist_type", "action", "trigger", "intent_at", "fired_at", "outcome",
                                     "outcome_at", "reconciled", "reason", "http_status", "latency_ms", "turn_id",
                                     "semester_key")}
        out["reconciled"] = bool(out["reconciled"])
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
        t = threading.Thread(target=self.restore_session, name="restore-session", daemon=True)
        t.start()
        self._threads.append(t)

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

    def close(self) -> None:
        self._stopping.set()
        self.stop_loops()
        if self._reconcile_thread is not None:
            self._reconcile_thread.join(10)
        if self._catalog_thread is not None:
            self._catalog_thread.join(10)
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


def term_name(term_id: str) -> str:
    names = {"HK01": "Học kỳ 1", "HK02": "Học kỳ 2", "HK03": "Học kỳ 3 (hè, phụ)"}
    return names.get(term_id, term_id)
