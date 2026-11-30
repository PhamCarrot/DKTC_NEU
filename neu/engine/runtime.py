from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from neu import adapter, schedule
from neu.auth import AuthLocked, AuthRejected, SingleFlightAuth
from neu.engine.budget import PRIO_CATALOG, PRIO_QUOTA, PRIO_READBACK, RequestBudget
from neu.engine.decide import Decider
from neu.engine.execute import Blocked, Reconciler, WriteExecutor
from neu.engine.gate import GateLoop
from neu.engine.swap import SwapRunner
from neu.engine.sync import RegisteredSync
from neu.engine.watch import WatchLoop
from neu.mutations import ReservationBook, WriteLocks
from neu.notify.browser import EventBus
from neu.notify.hub import Notifier
from neu.portal import AuthShim, PortalAmbiguous, PortalClient, PortalError, PortalNotSent, PortalSession
from neu.registrar import Registrar
from neu.secrets import KeyringSecretStore
from neu.semester import GateTracker, plan_semester_key
from neu.statefiles import clear_alert, load_alerts, record_alert
from neu.store import Store, new_id

log = logging.getLogger("neu.runtime")

PASSWORD_KEY = "portal-password"
TELEGRAM_TOKEN_KEY = "telegram-bot-token"
DISCORD_WEBHOOK_KEY = "discord-webhook-url"

DEFAULT_SETTINGS = {
    "auto_register_enabled": False,
    "credit_cap": 25,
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
    "credit_cap": ("int", (1, 60)),
    "max_req_per_sec": ("int", (1, 10)),
    "gate_concurrency": ("int", (1, 6)),
    "precheck_auto": ("bool", None),
    "sound_enabled": ("bool", None),
    "browser_notify_enabled": ("bool", None),
    "telegram_enabled": ("bool", None),
    "discord_enabled": ("bool", None),
}
TYPE_NAMES = {t["code"]: t["name"] for t in adapter.REGIST_TYPES}
ACTIVE_STATES = ("waiting", "held", "done", "unconfirmed", "stopped", "paused", "lost_seat")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.details = details or {}


class Runtime:
    Blocked = Blocked

    def __init__(self, data_dir: Path | str, *, api_base: str = adapter.PORTAL_API_BASE, secrets=None,
                 transport=None, portal_timeout: float = 10.0, budget: RequestBudget | None = None,
                 telegram_transport=None, discord_transport=None, watch_interval: float = 1.0,
                 closed_refresh: float = 30.0, quota_interval: float = 1.0, registered_interval: float = 30.0,
                 readback_window: float = 2.0):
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
        self.portal = PortalClient(api_base, self.budget, timeout=portal_timeout, transport=transport)
        self.gate = GateTracker()
        self.auth: SingleFlightAuth | None = None
        self.session: PortalSession | None = None
        self.authenticated = False
        self.study_programs: list[dict] = self.store.get_setting("study_programs", [])
        self.password_storage = "keyring"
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
            self.password_storage = "keyring"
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
        self.publish("gate", self.gate_state())
        if self.authenticated and self.program_id():
            self.refresh_catalog()
        self._publish_plan()
        return self.semester()

    def poll_quota(self) -> dict:
        session = self.session
        program = self.program_id()
        if session is None or not program:
            return self.gate_state()
        try:
            r = session.read("GET", adapter.EP_QUOTA, params={"StudyProgramID": program}, priority=PRIO_QUOTA)
            if r.status == 204:
                obs = self.gate.observe(http_status=204, plan_semester=self.semester_key())
            elif r.status == 200 and r.json_ok and isinstance(r.data, dict):
                obs = self.gate.observe(http_status=200, payload=r.data, plan_semester=self.semester_key())
            else:
                obs = self.gate.observe(http_status=r.status, payload=None,
                                        error=f"HTTP {r.status}" + ("" if r.json_ok else " (không phải JSON)"),
                                        plan_semester=self.semester_key())
        except (PortalNotSent, PortalAmbiguous) as e:
            obs = self.gate.observe(http_status=None, error=str(e), plan_semester=self.semester_key())
            self._check_circuit()
        except (AuthLocked, AuthRejected, RuntimeError) as e:
            obs = self.gate.observe(http_status=None, error=f"đăng nhập lại lỗi: {e}", plan_semester=self.semester_key())
            self._on_runtime_auth_failure(e)
        self.store.record_sync("quota", ok=self.gate.last_kind in ("live", "empty"), http_status=self.gate.last_http,
                               error=self.gate.last_error)
        self.on_quota(obs)
        return self.gate_state()

    def on_quota(self, obs: dict) -> None:
        if obs.get("changed"):
            gate = self.gate_state()
            self.publish("gate", gate)
            self.store.record_evidence("quota_transition", {"from": obs.get("previous"), "to": obs["status"],
                                                            "http_status": self.gate.last_http,
                                                            "payload": self.gate.payload(), "error": self.gate.last_error})
            if obs["status"] == "semester_mismatch":
                self.raise_alert("gate-semester-mismatch", severity="critical", kind="semester_mismatch",
                                 title="Quota thuộc học kỳ khác học kỳ đang soạn", message=gate["reason"],
                                 action_hint="gate_ack", dismissible=False)
            elif obs.get("previous") == "semester_mismatch":
                self.clear_alert("gate-semester-mismatch")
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
                self.on_gate_opened()
        if obs.get("latched_now"):
            gate = self.gate_state()
            self.raise_alert("gate-turn-changed", severity="critical", kind="turn_changed",
                             title="Đợt đăng ký đổi khi cổng đang mở", message=gate["reason"],
                             action_hint="gate_ack", dismissible=False)
            self.notifier.notify("turn_changed", "Đợt đăng ký đổi, bot khóa lệnh tự động", gate["reason"],
                                 severity="critical")

    BURST_SECONDS = 30.0
    FALSE_OPEN_MAX = 30

    @staticmethod
    def _new_burst(active: bool) -> dict:
        return {"active": active, "opened_at": time.time() if active else None, "baseline_done": not active,
                "success_seen": False,
                "probe": {"active": False, "attempts": 0, "max_attempts": 30, "target_item_id": None,
                          "last_message": None, "last_sent_at": 0.0}}

    def on_gate_opened(self) -> None:
        threading.Thread(target=self._gate_baseline, name="gate-baseline", daemon=True).start()

    def _gate_baseline(self) -> None:
        try:
            self.registered_sync.read_now()
        except Exception:
            log.exception("đọc mốc lớp đã đăng ký lỗi")
        with self._burst_lock:
            self.burst["baseline_done"] = True
        self.decider.kick()

    def on_gate_left_open(self) -> None:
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

    def refresh_catalog(self) -> list[dict]:
        session = self._require_session()
        sem, program = self.semester(), self.program_id()
        if not sem or not program:
            raise ApiError(409, "setup_incomplete", "Chọn chương trình học và học kỳ trước khi kéo danh mục.")
        key = sem["semester_key"]
        with self._catalog_lock:
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="catalog") as pool:
                list(pool.map(lambda t: self._refresh_type(session, program, sem, t["code"]), adapter.REGIST_TYPES))
        self._publish_plan()
        return self.catalog_types(key)

    def refresh_catalog_background(self) -> None:
        thread = self._catalog_thread
        if thread is not None and thread.is_alive():
            return

        def run() -> None:
            try:
                self.refresh_catalog()
            except Exception as e:
                log.warning("làm mới danh mục nền lỗi: %s", e)

        self._catalog_thread = threading.Thread(target=run, name="catalog-refresh", daemon=True)
        self._catalog_thread.start()

    def _refresh_type(self, session: PortalSession, program: str, sem: dict, code: str) -> None:
        key = sem["semester_key"]
        source = f"catalog:{code}"
        body = {adapter.P1: program, adapter.P2: code, adapter.P3: sem["year_study"], adapter.P4: sem["term_id"],
                adapter.P5: ""}
        try:
            r = session.read("POST", adapter.EP_CATALOG, json=body, priority=PRIO_CATALOG)
        except RuntimeError as e:
            self.store.record_sync(source, ok=False, semester_key=key, error=str(e))
            if isinstance(e, (AuthLocked, AuthRejected)):
                self._on_runtime_auth_failure(e)
            return
        if r.status != 200 or not r.json_ok or not isinstance(r.data, list):
            self.store.record_sync(source, ok=False, http_status=r.status, semester_key=key,
                                   error=f"HTTP {r.status} từ portal" + ("" if r.json_ok else " (không phải JSON)"))
            return
        courses = adapter.flatten_catalog(r.data, code)
        classes, failed, failed_ids = [], [], set()
        for c in courses:
            if self._stopping.is_set():
                return
            rows, err = self.fetch_course_classes(session, program, code, c["study_unit"])
            if rows is None:
                failed.append(f"{c['study_unit']}: {err}")
                failed_ids.add(c["study_unit"])
                continue
            classes.extend(rows)
        self.store.replace_catalog_type(key, code, [{
            "course_id": c["study_unit"], "name": c["name"], "credits": _num(c["credits"]),
            "group_path": c["group_path"], "is_elective": c["is_elective"]} for c in courses], classes,
            keep_course_ids=failed_ids)
        error = f"Đọc lớp lỗi ở {len(failed)} môn ({'; '.join(failed)[:200]})" if failed else None
        self.store.record_sync(source, ok=not failed, http_status=200, row_count=len(courses), semester_key=key,
                               error=error)

    def fetch_course_classes(self, session: PortalSession, program: str, regist_type: str, course_id: str,
                             priority: int = PRIO_CATALOG):
        try:
            r = session.read("POST", adapter.EP_CLASSES,
                             json={adapter.P1: program, adapter.P2: regist_type, adapter.P3: course_id},
                             priority=priority)
        except PortalError as e:
            return None, str(e)
        except (AuthLocked, AuthRejected, RuntimeError) as e:
            self._on_runtime_auth_failure(e)
            return None, f"đăng nhập lại lỗi: {e}"
        if r.status != 200 or not r.json_ok or not adapter.class_rows_valid(r.data):
            return None, f"HTTP {r.status}" + ("" if r.json_ok else " (không phải JSON)")
        now = time.time()
        out = []
        for row in r.data:
            slots, ok = schedule.parse(row.get(adapter.F_SCHEDULES))
            empty, current, maximum = adapter.seats_for(row)
            out.append({"class_id": adapter.class_id_of(row), "regist_type": regist_type,
                        "course_id": row.get(adapter.F_STUDY_UNIT) or course_id,
                        "schedule_raw": row.get(adapter.F_SCHEDULES), "slots": slots, "parse_ok": ok,
                        "professor": row.get(adapter.F_PROFESSOR), "max": maximum, "current": current,
                        "empty": empty, "raw": row, "updated_at": now})
        return out, None

    def catalog_types(self, semester_key: str | None = None) -> list[dict]:
        key = semester_key or self.semester_key()
        out = []
        counts = {}
        if key:
            for row in self.store.query("SELECT regist_type, COUNT(*) AS n FROM courses WHERE semester_key=?"
                                        " GROUP BY regist_type", (key,)):
                counts.setdefault(row["regist_type"], {})["courses"] = row["n"]
            for row in self.store.query("SELECT regist_type, COUNT(*) AS n FROM classes WHERE semester_key=?"
                                        " GROUP BY regist_type", (key,)):
                counts.setdefault(row["regist_type"], {})["classes"] = row["n"]
        for t in adapter.REGIST_TYPES:
            sync = self.store.get_sync(f"catalog:{t['code']}")
            if sync and sync.get("semester_key") != key:
                sync = None
            c = counts.get(t["code"], {})
            out.append({"code": t["code"], "name": t["name"], "course_count": c.get("courses", 0),
                        "class_count": c.get("classes", 0), "ok": bool(sync and sync["valid"]),
                        "error": (sync or {}).get("last_error") if sync else "Chưa kéo danh mục",
                        "fetched_at": (sync or {}).get("last_attempt_at")})
        return out

    def stale_after(self) -> float:
        interval = self.watch.actual_interval if self.watch else None
        if interval and self.gate.state(self.semester_key())["status"] == "open":
            return 2 * interval + 0.5
        return 65.0

    def class_view(self, row: dict, registered_ids: set[str] | None = None) -> dict:
        live = self.seats.get(row["class_id"])
        empty, current, maximum, updated = row.get("empty"), row.get("current"), row.get("max"), row.get("updated_at")
        if live:
            empty, current, maximum, updated = live["empty"], live["current"], live["max"], live["updated_at"]
        age = round(time.time() - updated, 2) if updated else None
        return {
            "class_id": row["class_id"], "course_id": row["course_id"], "course_name": row.get("course_name"),
            "regist_type": row["regist_type"], "credits": _num(row.get("credits")),
            "group_path": row.get("group_path"), "is_elective": bool(row.get("is_elective")),
            "professor": row.get("professor"), "max": maximum, "current": current, "empty": empty,
            "updated_at": updated, "age_seconds": age, "stale": age is None or age > self.stale_after(),
            "is_registered": row["class_id"] in (registered_ids or set()),
            "schedule_raw": row.get("schedule_raw"), "parse_ok": bool(row.get("parse_ok")),
            "slots": row.get("slots") or [],
        }

    def classes_view(self) -> list[dict]:
        key = self.semester_key()
        if not key:
            return []
        reg = {r["class_id"] for r in self.store.registered(key)}
        return [self.class_view(r, reg) for r in self.store.classes(key)]

    def find_class(self, class_id: str, regist_type: str | None = None) -> dict | None:
        key = self.semester_key()
        return self.store.class_row(key, class_id, regist_type) if key else None

    def registered_view(self) -> list[dict]:
        key = self.semester_key()
        if not key:
            return []
        out = []
        for r in self.store.registered(key):
            cls = self.find_class(r["class_id"], r.get("regist_type"))
            raw = r.get("raw") or {}
            base = cls or {"class_id": r["class_id"], "course_id": r.get("course_id"),
                           "course_name": raw.get(adapter.F_CLASS_NAME), "regist_type": r.get("regist_type") or "KH",
                           "credits": r.get("credits"), "schedule_raw": raw.get(adapter.F_SCHEDULES),
                           "parse_ok": r.get("parse_ok"), "slots": r.get("slots"),
                           "professor": raw.get(adapter.F_PROFESSOR)}
            view = self.class_view(base, {r["class_id"]})
            view["credits"] = _num(r.get("credits")) if r.get("credits") is not None else view["credits"]
            out.append(view)
        return out

    def registered_ids(self) -> set[str]:
        key = self.semester_key()
        return {r["class_id"] for r in self.store.registered(key)} if key else set()

    def registered_sync_view(self) -> dict:
        s = self.store.get_sync("registered")
        if not s or s.get("semester_key") != self.semester_key():
            return {"last_attempt_at": None, "last_success_at": None, "http_status": None, "row_count": None,
                    "valid": False, "error": "Chưa đọc lớp đã đăng ký (portal chỉ trả khi cổng mở)."}
        return {"last_attempt_at": s["last_attempt_at"], "last_success_at": s["last_success_at"],
                "http_status": s["http_status"], "row_count": s["row_count"], "valid": bool(s["valid"]),
                "error": s["last_error"]}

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

    def credits_view(self) -> dict:
        used = self.credits_used()
        cap = int(self.setting("credit_cap"))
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
        return {"used": used, "cap": cap, "remaining": (cap - used) if used is not None else None,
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
                options.append({"rank": o["rank"], "class_id": o["class_id"], "course_id": o["course_id"],
                                "course_name": c.get("course_name"), "regist_type": o["regist_type"],
                                "credits": _num(c.get("credits")), "stopped_reason": o["stopped_reason"],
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
        if not c or not c.get("parse_ok"):
            return []
        out = []
        for r in reg_rows:
            if r["class_id"] in (opt["class_id"], item["held_class_id"]) or not r.get("parse_ok"):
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

    def _option(self, ref: dict) -> dict:
        class_id = str((ref or {}).get("class_id") or "").strip()
        rtype = (ref or {}).get("regist_type")
        c = self.find_class(class_id, rtype) if class_id else None
        if not c:
            raise ApiError(404, "class_not_found", f"Không tìm thấy lớp {class_id} trong danh mục học kỳ đang soạn.")
        return {"class_id": c["class_id"], "course_id": c["course_id"], "regist_type": c["regist_type"]}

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
                options = [self._option(r) for r in [primary, *backups]]
                self._check_unique(options, item_id)
                ids = [o["class_id"] for o in options]
                if it["held_class_id"] and it["held_class_id"] not in ids:
                    raise ApiError(409, "held_option_required",
                                   f"Mục đang giữ lớp {it['held_class_id']} trên portal; không bỏ lớp đó khỏi danh sách được.")
                prev = {o["class_id"]: o for o in it["options"]}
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
            rest = [x["id"] for x in self._active_items()]
            self.store.reorder(self.semester_key(), rest)
        self._plan_changed()

    def resume_item(self, item_id: str) -> dict:
        with self.lock:
            it = self._get_item(item_id)
            if it["state"] not in ("stopped", "paused", "lost_seat"):
                raise ApiError(409, "not_resumable", "Chỉ tiếp tục được mục đang dừng, tạm dừng hoặc mất lớp.")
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
            "credit_cap": int(self.setting("credit_cap")),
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
        if "credit_cap" in updates:
            self.reopen_structural_stops()
        self.decider.kick()

    def _capability_check(self) -> None:
        if self.portal.destructive_locked:
            raise ApiError(403, "capability_locked", adapter.DESTRUCTIVE_LOCK_REASON)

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
        src = self.find_class(str(body.get("from_class_id") or ""), body.get("from_regist_type"))
        dst = self.find_class(str(body.get("to_class_id") or ""), body.get("to_regist_type"))
        if not src or not dst:
            raise ApiError(404, "class_not_found", "Không tìm thấy lớp nguồn hoặc đích.")
        if src["class_id"] not in self.registered_ids():
            raise ApiError(409, "not_registered", "Lớp nguồn không có trong danh sách đã đăng ký mới nhất.")
        if self.startup_pending():
            raise ApiError(409, "reconcile_pending", "Đang đối soát lệnh chưa rõ kết quả sau khởi động.")
        item = next((it for it in self._active_items() if it["held_class_id"] == src["class_id"]), None)
        if item and item["state"] == "unconfirmed":
            raise ApiError(409, "item_locked", "Mục đang chờ đối soát (bất biến 5).")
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

    def gate_acknowledge(self) -> dict:
        status = self.gate_state()["status"]
        if status == "semester_mismatch":
            q = self.gate.payload() or {}
            year, term = q.get(adapter.F_QUOTA_YEAR), q.get(adapter.F_QUOTA_TERM)
            if not year or not term:
                raise ApiError(409, "nothing_to_acknowledge", "Không có học kỳ nào của quota để chuyển sang.")
            self.store.set_setting("semester", {"year_study": str(year), "term_id": str(term)})
            self.seats.clear()
        elif status != "turn_changed":
            raise ApiError(409, "nothing_to_acknowledge", "Cổng không ở trạng thái cần xác nhận.")
        self.gate.acknowledge()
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

    def capabilities(self) -> dict:
        locked = self.portal.destructive_locked
        return {"register_enabled": True, "drop_enabled": not locked, "transfer_enabled": not locked,
                "lock_reason": adapter.DESTRUCTIVE_LOCK_REASON if locked else None}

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

    def watch_targets(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for it in self._active_items():
            if it["state"] in ("done", "paused"):
                continue
            for o in it["options"]:
                key = (o["course_id"], o["regist_type"])
                if key not in out:
                    out.append(key)
        return out

    def watch_hot(self) -> bool:
        status = self.gate_state()["status"]
        return status == "open" or (status == "unknown" and self._last_definite_gate == "open")

    def plan_class_ids(self) -> set[str]:
        return {o["class_id"] for it in self._active_items() for o in it["options"]}

    def apply_seat_round(self, results, due, *, ts: float, publish: bool = True) -> list[dict]:
        key = self.semester_key()
        batch, changed_rows, openings = [], [], []
        plan_ids = self.plan_class_ids()
        for (_course_id, rtype), (rows, _err) in zip(due, results, strict=True):
            if rows is None:
                continue
            for row in rows:
                cid = row["class_id"]
                prev = self.seats.get(cid)
                self.seats[cid] = {"empty": row["empty"], "current": row["current"], "max": row["max"], "updated_at": ts}
                self.raw[cid] = row["raw"]
                batch.append({"class_id": cid, "regist_type": rtype, "empty": row["empty"],
                              "current": row["current"], "max": row["max"]})
                if prev is None or (prev["empty"], prev["current"], prev["max"]) != (row["empty"], row["current"], row["max"]):
                    changed_rows.append(row)
                    if prev is not None:
                        self.store.record_seat_event(cid, key, prev["empty"], row["empty"], ts)
                    if (row["empty"] or 0) > 0 and (prev is None or not prev["empty"]) and cid in plan_ids:
                        openings.append(row)
                elif key and cid in plan_ids and self.store.class_row(key, cid, row["regist_type"]) is None:
                    changed_rows.append(row)
        if changed_rows and key:
            self.store.upsert_classes(key, changed_rows)
        if publish:
            self.publish_seat_batch(batch, ts=ts)
        for row in openings:
            self.notifier.notify("seat_open", f"Có ghế: {row['class_id']}", f"Còn {row['empty']}/{row['max']} chỗ.")
        self.on_seats(openings)
        return batch

    def publish_seat_batch(self, batch: list[dict], ts: float | None = None) -> None:
        if batch:
            self.publish("seat_batch", {"updated_at": ts or time.time(), "classes": batch})
        self._check_circuit()
        self.publish("health", self.health_view())

    def on_seats(self, openings: list[dict]) -> None:
        self.decider.kick()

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

    def apply_registered(self, snap) -> None:
        key = self.semester_key()
        if not key:
            return
        before = self.registered_ids()
        self.store.replace_registered(key, snap.rows)
        after = snap.ids
        changed_items = False
        for it in self._active_items():
            if self.locks.busy_item(it["id"]) or it["state"] == "unconfirmed":
                continue
            held = it["held_class_id"]
            if held and held in before and held not in after and it["state"] in ("held", "done"):
                if held in self._expected_removals:
                    continue
                self.store.update_item(it["id"], state="paused", held_class_id=None, held_rank=None,
                                       stop_reason=f"Lớp {held} không còn trong danh sách đã đăng ký (bị hủy ngoài bot)."
                                                   " Bot không tự đăng ký lại; bấm Tiếp tục canh nếu muốn.")
                self.notifier.notify("lost_class", f"Lớp {held} biến mất khỏi danh sách đã đăng ký",
                                     "Mục chuyển Tạm dừng; bot không tự đăng ký lại.")
                changed_items = True
            elif not held and it["state"] == "waiting":
                rank = next((o["rank"] for o in it["options"] if o["class_id"] in after), None)
                if rank is not None:
                    cid = it["options"][rank]["class_id"]
                    self.store.update_item(it["id"], held_class_id=cid, held_rank=rank,
                                           state="done" if rank == 0 else "held")
                    changed_items = True
        self._expected_removals &= after | set()
        if before != after or changed_items:
            self._emit_plan()
        self.publish("registered", {"registered": self.registered_view(), "registered_sync": self.registered_sync_view()})
        self.on_registered_changed(before, after)

    def on_registered_changed(self, before: set[str], after: set[str]) -> None:
        if before != after:
            self.reopen_structural_stops()
        self.decider.kick()

    def sync_registered(self) -> dict:
        snap = self.registered_sync.read_now()
        if snap.valid:
            self.reconcile_tick(wait=True)
        else:
            self.publish("registered", {"registered": self.registered_view(), "registered_sync": self.registered_sync_view()})
        return {"registered_sync": self.registered_sync_view()}

    def reconcile_tick(self, wait: bool = False) -> None:
        t = self._reconcile_thread
        if t is not None and t.is_alive():
            if wait:
                t.join(10)
            return
        t = threading.Thread(target=self._reconcile_once, name="reconcile", daemon=True)
        self._reconcile_thread = t
        t.start()
        if wait:
            t.join(10)

    def _reconcile_once(self) -> None:
        try:
            for attempt, verdict in self.reconciler.tick():
                self.on_reconciled(attempt, verdict)
        except Exception:
            log.exception("đối soát lỗi")

    def on_reconciled(self, attempt: dict, verdict: str) -> None:
        aid = attempt["attempt_id"]
        if verdict == "effective":
            fields = {"outcome": "verified", "reconciled": True, "outcome_at": time.time(),
                      "reason": "Đối soát: readback thấy kết quả của lệnh."}
        else:
            fields = {"outcome": "rejected", "reconciled": True, "outcome_at": time.time(),
                      "reason": "Đối soát: hai lần readback hợp lệ, cách nhau một cửa sổ chờ, đều cho thấy lệnh không có hiệu lực."}
        self.store.update_attempt(aid, **fields)
        self.reservations.release(aid)
        attempt = {**attempt, **fields}
        self.publish("attempt", self.attempt_view(attempt))
        self.after_reconciled(attempt, verdict)

    def after_reconciled(self, attempt: dict, verdict: str) -> None:
        self._startup_ids.discard(attempt["attempt_id"])
        item_id = attempt.get("item_id")
        it = self.store.plan_item(item_id) if item_id else None
        if self.swaps.after_reconciled(attempt, verdict, it):
            self._emit_plan()
            self.decider.kick()
            return
        if not it:
            self.decider.kick()
            return
        if attempt["action"] == "regist" and verdict == "effective":
            self._mark_held(it, attempt["class_id"])
        elif (attempt["action"] == "regist" and it["state"] == "unconfirmed"
              and self.ineffective_count(item_id, attempt["class_id"]) >= 2):
            self.store.update_item(item_id, state="stopped",
                                   stop_reason=f"Đã gửi lại {attempt['class_id']} một lần sau đối soát mà vẫn không có hiệu lực."
                                               " Kiểm tra trên portal rồi bấm Tiếp tục canh.")
        elif it["state"] == "unconfirmed":
            reg = self.registered_ids()
            held = it["held_class_id"] if it["held_class_id"] in reg else None
            rank = next((o["rank"] for o in it["options"] if o["class_id"] == held), None)
            self.store.update_item(item_id, state="waiting" if held is None else ("done" if rank == 0 else "held"),
                                   held_class_id=held, held_rank=rank, stop_reason=None)
        self._emit_plan()
        self.decider.kick()

    def _mark_held(self, it: dict, class_id: str) -> None:
        rank = next((o["rank"] for o in it["options"] if o["class_id"] == class_id), None)
        if rank is None:
            return
        self.store.update_item(it["id"], held_class_id=class_id, held_rank=rank,
                               state="done" if rank == 0 else "held", stop_reason=None)

    def _item_of(self, class_id: str, item_id: str | None = None) -> tuple[dict | None, int | None]:
        for it in self._active_items():
            if item_id and it["id"] != item_id:
                continue
            for o in it["options"]:
                if o["class_id"] == class_id:
                    return it, o["rank"]
        return None, None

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
        for r in reg:
            rc = self.find_class(r["class_id"]) or {}
            name = rc.get("course_name") or r["class_id"]
            if r.get("course_id") and r["course_id"] == cls["course_id"]:
                conflicts.append(f"Đã đăng ký môn này ở lớp {r['class_id']}")
                continue
            if cls.get("parse_ok") and r.get("parse_ok"):
                weeks = schedule.overlap_weeks(cls["slots"], r["slots"])
                if weeks:
                    conflicts.append(f"{name} ({r['class_id']}) · {schedule.format_weeks(weeks)}")
        used = self.credits_used()
        cap = int(self.setting("credit_cap"))
        credits = _num(cls.get("credits")) or 0
        reserved = self.reservations.total_credits() if include_reservations else 0
        exceeded = used is not None and used + reserved + credits > cap
        note = (f"{used:g} + {credits:g} = {used + credits:g} / {cap} TC" if used is not None
                else f"Chưa rõ tín chỉ đã dùng (trần {cap} TC)")
        return {"parse_ok": bool(cls.get("parse_ok")), "conflicts": conflicts, "credit_exceeded": exceeded,
                "credit_note": note, "used": used, "cap": cap, "credits": credits}

    def precheck(self, body: dict) -> dict:
        session = self._require_session()
        cls = self.find_class(str(body.get("class_id") or ""), body.get("regist_type"))
        if not cls:
            raise ApiError(404, "class_not_found", "Không tìm thấy lớp trong danh mục học kỳ đang soạn.")
        live, raw = self._sample(cls, refresh_if_stale=True)
        if not raw:
            raise ApiError(409, "no_class_object", "Chưa có đối tượng lớp để hỏi server; bấm làm mới danh mục.")
        registrar = Registrar(session.httpx_shim, AuthShim(session), self.portal.api_base)
        try:
            server = registrar.check_exits([raw], self.program_id())
        except Exception as e:
            raise ApiError(502, "precheck_failed", f"Không hỏi được server (CheckExitsRegist): {e}") from e
        if not isinstance(server, dict):
            raise ApiError(502, "precheck_failed", "CheckExitsRegist trả dữ liệu không đúng dạng.")
        allowed, reason = self.gate.allows("regist", self.semester_key())
        local = self._local_checks(cls, include_reservations=True)
        is_full = bool(server.get(adapter.F_CHK_FULL))
        is_conflict = bool(server.get(adapter.F_CHK_CONFLICT))
        message = server.get(adapter.F_CHK_MESSAGE) or ("Hợp lệ: còn chỗ, không trùng lịch" if not (is_full or is_conflict) else "")
        age = round(time.time() - live["updated_at"], 2) if live.get("updated_at") else None
        result = {
            "class_id": cls["class_id"], "regist_type": cls["regist_type"],
            "ok": bool(allowed and not is_full and not is_conflict and local["parse_ok"] and not local["conflicts"]
                       and not local["credit_exceeded"]),
            "gate_open": allowed, "gate_reason": reason,
            "server_check": {"is_full": is_full, "is_conflict": is_conflict, "message": message},
            "local_check": {"parse_ok": local["parse_ok"], "conflicts": local["conflicts"],
                            "credit_exceeded": local["credit_exceeded"], "credit_note": local["credit_note"],
                            "empty": live.get("empty"), "age_seconds": age},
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
        why = self.reservations.check(course=cls["course_id"], credits=local["credits"], slots=cls["slots"],
                                      parse_ok=bool(cls["parse_ok"]), used=local["used"], cap=local["cap"])
        if why:
            return self._manual_result(self.executor._blocked(self._blank_attempt(target, item), f"Sổ giữ chỗ chặn: {why}."), item)
        attempt = self.executor.run(
            action="regist", objs=[raw], target=target, item_id=item["id"] if item else None, trigger="manual",
            courses=[cls["course_id"]],
            reservation={"course": cls["course_id"], "credits": local["credits"], "slots": cls["slots"],
                         "parse_ok": bool(cls["parse_ok"]), "item_id": item["id"] if item else None})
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
        if outcome == "verified":
            self.notifier.notify("registered", f"Đã đăng ký {cid}", "Readback đã thấy lớp.")
        elif outcome == "rejected":
            self.notifier.notify("rejected", f"Portal từ chối {cid}", attempt.get("reason") or "")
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
                self.store.update_item(it["id"], state="stopped", stop_reason=attempt.get("reason"))
            elif kind == "already":
                self.registered_sync.read_now()
            elif absorbed:
                pass
            elif kind in ("unknown", "fail_200", "conflict", "unauthorized") and rank is not None:
                self.store.update_option(it["id"], rank, stopped_reason=attempt.get("reason") or "Portal từ chối")
        self._emit_plan()

    def test_notify(self) -> dict:
        return {"results": self.notifier.test()}

    def _recover_intents(self) -> None:
        for a in self.store.attempts(open_only=True, limit=1000):
            self.store.update_attempt(a["attempt_id"], outcome="unconfirmed", outcome_at=time.time(),
                                      reason="Tiến trình dừng giữa chừng sau khi ghi intent: lệnh có thể đã rời máy."
                                             " Đối soát trước mọi lệnh ghi.")
            if a.get("item_id") and self.store.plan_item(a["item_id"]):
                self.store.update_item(a["item_id"], state="unconfirmed",
                                       stop_reason="Có lệnh ghi chưa rõ kết quả từ lần chạy trước; mục bị khóa tới khi đối soát xong.")
        for a in self.reconciler.pending():
            self._startup_ids.add(a["attempt_id"])
            if a["action"] == "regist":
                c = self.store.class_row(a.get("semester_key") or self.semester_key() or "", a["class_id"]) or {}
                self.reservations.reserve(a["attempt_id"], course=a.get("course_id") or c.get("course_id") or a["class_id"],
                                          credits=_num(c.get("credits")), slots=c.get("slots") or [],
                                          parse_ok=bool(c.get("parse_ok")), item_id=a.get("item_id"))

    def startup_pending(self) -> bool:
        if not self._startup_ids:
            return False
        open_ids = {a["attempt_id"] for a in self.reconciler.pending()}
        self._startup_ids &= open_ids
        return bool(self._startup_ids)

    def auto_writes_allowed(self) -> bool:
        return (bool(self.setting("auto_register_enabled")) and self.authenticated and self.session is not None
                and not self.startup_pending() and not (self.auth and self.auth.locked))

    def class_credits(self, cls: dict) -> float:
        return _num(cls.get("credits")) or 0

    def structural_reason(self, cls: dict, *, held: str | None = None) -> str | None:
        if not cls.get("parse_ok"):
            return f"Lịch của {cls['class_id']} không đọc được; đường tự động không coi đó là không trùng (bất biến 12)."
        key = self.semester_key()
        for r in self.store.registered(key):
            if r["class_id"] in (cls["class_id"], held):
                continue
            if r.get("course_id") and r["course_id"] == cls["course_id"]:
                return f"Đã đăng ký môn {cls['course_id']} ở lớp {r['class_id']}."
            if not r.get("parse_ok"):
                return f"Lịch của lớp đã đăng ký {r['class_id']} không đọc được; không chứng minh được không trùng."
            weeks = schedule.overlap_weeks(cls["slots"], r["slots"])
            if weeks:
                return f"{cls['class_id']} trùng lịch với lớp đã đăng ký {r['class_id']} ({schedule.format_weeks(weeks)})."
        used = self.credits_used()
        cap = int(self.setting("credit_cap"))
        if used is not None and used + self.class_credits(cls) > cap:
            return f"Vượt trần tín chỉ: {used:g} + {self.class_credits(cls):g} > {cap}."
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
            registrar = Registrar(self.session.httpx_shim, AuthShim(self.session), self.portal.api_base)
            res = registrar.check_exits([self.raw[cls["class_id"]]], self.program_id())
        except Exception as e:
            log.warning("precheck_auto lỗi: %s", e)
            return False
        return not (res.get(adapter.F_CHK_FULL) or res.get(adapter.F_CHK_CONFLICT))


def term_name(term_id: str) -> str:
    names = {"HK01": "Học kỳ 1", "HK02": "Học kỳ 2", "HK03": "Học kỳ 3 (hè, phụ)"}
    return names.get(term_id, term_id)


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else f
