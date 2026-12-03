from __future__ import annotations

import logging

from neu import adapter
from neu.auth import AuthLocked, AuthRejected, SingleFlightAuth
from neu.engine import ApiError
from neu.engine.gate import GateLoop
from neu.engine.watch import WatchLoop
from neu.portal import PortalError, PortalSession
from neu.secrets import MemorySecretStore
from neu.semester import GateTracker

log = logging.getLogger("neu.runtime")

PASSWORD_KEY = "portal-password"


class SessionMixin:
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
        with self._login_lock:
            return self._login(username, password, study_program_id, background_catalog)

    def _login(self, username, password, study_program_id, background_catalog) -> dict:
        if not isinstance(username, str) or not isinstance(password, str) or (
            study_program_id is not None and not isinstance(study_program_id, str)
        ):
            raise ApiError(400, "invalid_body", "Tài khoản, mật khẩu và chương trình học phải là chuỗi.")
        username = username.strip()
        if not username or not password:
            raise ApiError(400, "missing_fields", "Vui lòng nhập đầy đủ tài khoản và mật khẩu.")
        candidate = self._login_candidate
        if candidate is None or (not candidate.locked and candidate.username != username):
            candidate = SingleFlightAuth(self.portal.api_base, username, password)
            self._login_candidate = candidate
        candidate.set_password(password)
        if not self.authenticated:
            self.auth = candidate
        session = PortalSession(self.portal, candidate)
        try:
            session.token()
        except AuthLocked as e:
            raise ApiError(423, "auth_locked", str(e) or "Đăng nhập đang bị ngắt mạch.",
                           {"auth_failed_attempts": candidate.failures}) from e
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
            if self._stopping.is_set():
                raise ApiError(409, "setup_incomplete", "Ứng dụng đang tắt.")
            if self.authenticated and self.auth and self.auth.username != username:
                self.store.clear_portal_cache()
            self._reset_context()
            self.auth, self.session = candidate, session
            self._login_candidate = None
            self.authenticated = True
        data = candidate.login_data
        self.store.set_setting("username", username)
        self.store.set_setting("full_name", data.get("FullName"))
        self.store.set_setting("login_id", data.get("Id"))
        try:
            self.secrets.set(PASSWORD_KEY, password)
            self.password_storage = "memory" if isinstance(self.secrets, MemorySecretStore) else "keyring"
        except Exception as e:
            log.warning("không lưu được mật khẩu vào Credential Manager: %s", type(e).__name__)
            self.password_storage = "memory"
        self._load_programs(study_program_id)
        self.semesters(refresh=True)
        self.poll_quota()
        if self.semester() and self.program_id():
            if background_catalog:
                self.refresh_catalog_background()
            else:
                self.refresh_catalog()
        self.on_logged_in()
        try:
            alerts = self.alerts()
        except OSError as error:
            log.warning("Không đọc được cảnh báo khi đăng nhập: %s", type(error).__name__)
            alerts = []
        for alert in alerts:
            if alert["kind"] == "auth_locked":
                self.try_clear_alert(alert["id"])
        return self.session_view()

    def on_logged_in(self) -> None:
        self.start_loops()
        self.publish("session", self.session_view())

    def start_loops(self) -> None:
        with self._loops_lock:
            if self._stopping.is_set():
                return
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
        with self._login_lock:
            if self.auth:
                self.auth.unlock()
            if self._login_candidate:
                self._login_candidate.unlock()
        return self.session_view()

    def logout(self) -> dict:
        with self._login_lock:
            with self.lock:
                self.authenticated = False
                self.session = None
                self._reset_context()
            self.stop_loops()
            with self.lock:
                self.auth = self._login_candidate = None
            try:
                self.secrets.delete(PASSWORD_KEY)
            except Exception as e:
                log.warning("không xóa được mật khẩu đã lưu: %s", type(e).__name__)
        return self.session_view()

    def read_context(self) -> tuple:
        with self.lock:
            return self.session, self.program_id(), self.semester_key(), self._context_generation

    def _reset_plan_samples(self) -> None:
        self._context_generation += 1
        self.seats.clear()
        self.raw.clear()
        self.full_marks.clear()
        self._unknown_retries.clear()
        self._missing_reg_checked.clear()
        self._prechecks.clear()
        self._expected_removals.clear()
        self.registered_sync.last = None
        self._last_credit_cap = None
        if self.watch:
            self.watch.reset_context()

    def _reset_context(self) -> None:
        self._reset_plan_samples()
        self.gate = GateTracker()
        with self._burst_lock:
            self.burst = self._new_burst(active=False)
            self._last_definite_gate = None
        if self.gate_loop:
            self.gate_loop.request_sync()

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
        with self.lock:
            self._require_session()
            if not isinstance(program_id, str) or program_id not in {p["id"] for p in self.study_programs}:
                raise ApiError(400, "invalid_program", "Chương trình học không thuộc tài khoản này.")
            if self.program_id() != program_id:
                self.store.clear_portal_cache()
                self.store.set_setting("study_program_id", program_id)
                self._reset_context()
        self.poll_quota()
        if self.semester():
            self.refresh_catalog()
        return self.session_view()

    def semesters(self, *, refresh: bool = False) -> dict:
        cached = self._year_terms or self.store.get_setting("year_terms")
        if self.authenticated and (refresh or not cached):
            context = self.read_context()
            try:
                r = self._require_session().read("GET", adapter.EP_YEAR_TERM)
                if r.status == 200 and r.json_ok and isinstance(r.data, dict):
                    years, terms = r.data.get("YearStudys"), r.data.get("TermIDs")
                    if isinstance(years, list) and isinstance(terms, list):
                        with self.lock:
                            if context == self.read_context():
                                cached = self._year_terms = {"years": [str(y) for y in years if y],
                                                             "terms": [str(t) for t in terms if t]}
                                self.store.set_setting("year_terms", cached)
            except (PortalError, AuthLocked, AuthRejected, RuntimeError) as e:
                log.warning("không đọc được danh sách học kỳ: %s", type(e).__name__)
        cached = cached or {"years": [], "terms": []}
        return {"years": cached["years"], "terms": [{"id": t, "name": term_name(t)} for t in cached["terms"]],
                "current": self.semester()}

    def set_semester(self, year_study: str, term_id: str) -> dict:
        if not isinstance(year_study, str) or not isinstance(term_id, str) or not year_study.strip() or not term_id.strip():
            raise ApiError(400, "missing_fields", "Chọn năm học và kỳ.")
        with self.lock:
            if self.gate_state()["status"] == "open":
                raise ApiError(409, "gate_open", "Không thể đổi học kỳ đang soạn khi cổng đăng ký đang mở.")
            self.store.set_setting("semester", {"year_study": year_study.strip(), "term_id": term_id.strip()})
            self._reset_context()
        self.publish("gate", self.gate_state())
        if self.authenticated and self.program_id():
            self.refresh_catalog()
        self._publish_plan()
        return self.semester()



def term_name(term_id: str) -> str:
    names = {"HK01": "Học kỳ 1", "HK02": "Học kỳ 2", "HK03": "Học kỳ 3 (hè, phụ)"}
    return names.get(term_id, term_id)
