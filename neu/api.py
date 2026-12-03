from __future__ import annotations

import hmac
import json
import queue
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, request, send_from_directory, stream_with_context
from werkzeug.exceptions import HTTPException

from neu.engine.runtime import ApiError, Runtime
from neu.registrar import normalize_regist_type

LOCAL_HOSTS = {"127.0.0.1", "localhost"}
TOKEN_PLACEHOLDER = "%%NEU_MUTATION_TOKEN%%"
KEEPALIVE_SECONDS = 20.0
CSP = ("default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")


def _sse(event_id: str | None, event: str, data) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def create_app(runtime: Runtime, *, ui_dir: Path | str, token: str | None = None) -> Flask:
    ui_dir = Path(ui_dir).resolve()
    app = Flask(__name__, static_folder=None)
    app.config["NEU_TOKEN"] = token or secrets.token_hex(32)
    app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
    app.json.ensure_ascii = False
    rt = runtime

    def err(status: int, code: str, message: str, details=None):
        resp = jsonify(error=message, code=code, details=details or {})
        resp.status_code = status
        return resp

    def local_port(value: str | None, *, host: bool = False) -> int | None:
        if not value or any(c.isspace() for c in value):
            return None
        try:
            parts = urlsplit(f"{request.scheme}://{value}" if host else value)
            if (parts.scheme not in ("http", "https") or parts.hostname not in LOCAL_HOSTS
                    or parts.username is not None or parts.password is not None
                    or (host and (parts.path or parts.query or parts.fragment))):
                return None
            return parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            return None

    @app.before_request
    def guard():
        raw_host = request.environ.get("HTTP_HOST")
        if local_port(raw_host, host=True) is None or not request.host:
            return err(403, "foreign_host", "Host không phải máy này.")
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            sent = request.headers.get("X-NEU-Token", "")
            if not hmac.compare_digest(sent.encode(), app.config["NEU_TOKEN"].encode()):
                return err(403, "invalid_token", "Phiên server đã khởi động lại hoặc thiếu token. Tải lại trang (F5).")
            for header in ("Origin", "Referer"):
                expected = request.environ.get("SERVER_PORT") or local_port(raw_host, host=True)
                if header in request.headers and local_port(request.headers[header]) != int(expected):
                    return err(403, "foreign_origin", "Yêu cầu đến từ nguồn ngoài máy này.")
        return None

    @app.after_request
    def headers(resp: Response):
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        if request.path.startswith("/api/") or request.path == "/":
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.errorhandler(ApiError)
    def api_error(e: ApiError):
        return err(e.status, e.code, str(e), e.details)

    @app.errorhandler(404)
    def not_found(_e):
        return err(404, "not_found", "Không có đường dẫn này.")

    @app.errorhandler(405)
    def bad_method(_e):
        return err(405, "method_not_allowed", "Phương thức không hỗ trợ.")

    @app.errorhandler(Exception)
    def crash(e: Exception):
        if isinstance(e, HTTPException):
            return err(e.code or 500, "payload_too_large" if e.code == 413 else "http_error",
                       e.description or "Lỗi HTTP.")
        app.logger.error("lỗi không lường trước: %s", type(e).__name__)
        return err(500, "internal_error", f"Lỗi nội bộ ({type(e).__name__}).")

    def body() -> dict:
        if not request.get_data(cache=True):
            return {}
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ApiError(400, "invalid_body", "Body phải là JSON object.")
        return data

    def action_body() -> dict:
        data = body()
        for key in ("class_id", "from_class_id", "to_class_id", "regist_type", "from_regist_type", "to_regist_type",
                    "item_id", "precheck_id"):
            if data.get(key) is not None and not isinstance(data[key], str):
                raise ApiError(400, "invalid_body", f"{key} phải là chuỗi.")
        for key in ("regist_type", "from_regist_type", "to_regist_type"):
            if data.get(key):
                try:
                    data[key] = normalize_regist_type(data[key])
                except ValueError as error:
                    raise ApiError(400, "invalid_body", f"{key} không hợp lệ.") from error
        for key in ("acknowledge_warnings", "confirm_cross_course_risk"):
            if key in data and not isinstance(data[key], bool):
                raise ApiError(400, "invalid_body", f"{key} phải là true/false.")
        return data

    @app.get("/")
    def index():
        html = (ui_dir / "index.html").read_text(encoding="utf-8").replace(TOKEN_PLACEHOLDER, app.config["NEU_TOKEN"])
        return Response(html, mimetype="text/html", headers={"Cache-Control": "no-store"})

    @app.get("/<path:filename>")
    def ui_file(filename: str):
        parts = filename.split("/")
        if (parts[0].lower() == "api" or ":" in filename or "\\" in filename
                or any(not part or part.endswith((".", " ")) for part in parts)):
            return err(404, "not_found", "Không có đường dẫn này.")
        try:
            target = (ui_dir / filename).resolve(strict=True)
            relative = target.relative_to(ui_dir)
        except (OSError, RuntimeError, ValueError):
            return err(404, "not_found", "Không có đường dẫn này.")
        if target == (ui_dir / "index.html").resolve():
            return err(404, "not_found", "Không có đường dẫn này.")
        resp = send_from_directory(ui_dir, relative.as_posix())
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/api/session")
    def get_session():
        return jsonify(rt.session_view())

    @app.post("/api/session")
    def post_session():
        b = body()
        return jsonify(ok=True, session=rt.login(b.get("username"), b.get("password"), b.get("study_program_id"),
                                                 background_catalog=True))

    @app.delete("/api/session")
    def delete_session():
        return jsonify(ok=True, session=rt.logout())

    @app.post("/api/session/unlock")
    def unlock():
        return jsonify(ok=True, session=rt.unlock_auth())

    @app.put("/api/session/program")
    def put_program():
        return jsonify(ok=True, session=rt.set_program(body().get("study_program_id") or body().get("id")))

    @app.get("/api/semesters")
    def get_semesters():
        return jsonify(rt.semesters())

    @app.put("/api/semester")
    def put_semester():
        b = body()
        return jsonify(ok=True, semester=rt.set_semester(b.get("year_study"), b.get("term_id")))

    @app.get("/api/state")
    def state():
        return jsonify(rt.snapshot())

    @app.get("/api/classes")
    def classes():
        course_id = request.args.get("course_id") or None
        include_hidden = request.args.get("include_hidden", "").lower() in ("1", "true")
        return jsonify(classes=rt.classes_view(course_id, include_hidden), catalog_types=rt.catalog_types())

    @app.post("/api/classes/refresh")
    def refresh():
        return jsonify(ok=True, catalog_types=rt.refresh_catalog())

    @app.get("/api/plan")
    def plan():
        return jsonify(items=rt.plan_view(), plan_other_semesters=rt.other_semester_counts())

    @app.post("/api/plan/items")
    def add_item():
        return jsonify(ok=True, item=rt.add_item(body()))

    @app.patch("/api/plan/items/<item_id>")
    def patch_item(item_id):
        return jsonify(ok=True, item=rt.patch_item(item_id, body()))

    @app.delete("/api/plan/items/<item_id>")
    def delete_item(item_id):
        rt.delete_item(item_id)
        return jsonify(ok=True)

    @app.post("/api/plan/items/<item_id>/resume")
    def resume_item(item_id):
        return jsonify(ok=True, item=rt.resume_item(item_id))

    @app.post("/api/plan/items/<item_id>/resolve-unconfirmed")
    def resolve_unconfirmed(item_id):
        return jsonify(ok=True, **rt.resolve_unconfirmed(item_id, body()))

    @app.post("/api/attempts/<attempt_id>/resolve-unconfirmed")
    def resolve_unconfirmed_attempt(attempt_id):
        return jsonify(ok=True, **rt.resolve_unconfirmed_attempt(attempt_id, body()))

    @app.post("/api/plan/order")
    def order():
        rt.reorder(body().get("item_ids"))
        return jsonify(ok=True)

    @app.post("/api/registered/sync")
    def sync_registered():
        return jsonify(ok=True, **rt.sync_registered())

    @app.post("/api/bot/retry")
    def bot_retry():
        return jsonify(rt.bot_retry())

    @app.post("/api/gate/acknowledge")
    def gate_ack():
        return jsonify(rt.gate_acknowledge())

    @app.get("/api/alerts")
    def alerts():
        return jsonify(alerts=rt.alerts())

    @app.delete("/api/alerts/<alert_id>")
    def dismiss_alert(alert_id):
        rt.dismiss_alert(alert_id)
        return jsonify(ok=True)

    @app.post("/api/actions/precheck")
    def precheck():
        return jsonify(rt.precheck(action_body()))

    @app.post("/api/actions/register")
    def register():
        return jsonify(ok=True, **rt.register(action_body()))

    @app.post("/api/actions/drop")
    def drop():
        return jsonify(ok=True, **rt.drop(action_body()))

    @app.post("/api/actions/swap")
    def swap():
        return jsonify(ok=True, **rt.swap(action_body()))

    @app.get("/api/attempts")
    def attempts():
        args = request.args
        try:
            limit = max(1, min(2000, int(args.get("limit", 500))))
        except ValueError:
            raise ApiError(400, "invalid_limit", "limit phải là số nguyên.") from None
        return jsonify(attempts=rt.attempts_view(outcome=args.get("outcome") or None, action=args.get("action") or None,
                                                 item_id=args.get("item_id") or None, limit=limit))

    @app.get("/api/settings")
    def get_settings():
        return jsonify(rt.settings_view())

    @app.patch("/api/settings")
    def patch_settings():
        return jsonify(ok=True, settings=rt.patch_settings(body()))

    @app.put("/api/credit-schedule")
    def put_credit_schedule():
        return jsonify(ok=True, **rt.set_credit_schedule(body()))

    @app.delete("/api/credit-schedule")
    def delete_credit_schedule():
        return jsonify(ok=True, **rt.clear_credit_schedule())

    @app.post("/api/notify/test")
    def notify_test():
        return jsonify(ok=True, **rt.test_notify())

    @app.get("/api/events")
    def events():
        last_id = request.headers.get("Last-Event-ID") or request.args.get("last_event_id")
        bus = rt.bus
        def gen():
            q = bus.subscribe()
            try:
                backlog = bus.since(last_id)
                yield "retry: 2000\n\n"
                yield _sse(None, "ping", {"server_time": time.time()})
                sent = 0
                if backlog is None:
                    cursor = bus.current_id()
                    sent = int(cursor.split(":")[1])
                    yield _sse(cursor, "stream_gap", {"reason": "restart_or_overflow"})
                else:
                    for ev_id, ev, data in backlog:
                        sent = max(sent, int(ev_id.split(":")[1]))
                        yield _sse(ev_id, ev, data)
                while not rt._stopping.is_set():
                    if getattr(q, "overflow", False):
                        bus.unsubscribe(q)
                        q = bus.subscribe()
                        cursor = bus.current_id()
                        sent = int(cursor.split(":")[1])
                        yield _sse(cursor, "stream_gap", {"reason": "restart_or_overflow"})
                        continue
                    try:
                        message = q.get(timeout=KEEPALIVE_SECONDS)
                        if message is None:
                            return
                        ev_id, ev, data = message
                    except queue.Empty:
                        yield ": keepalive\n\n"
                        continue
                    if int(ev_id.split(":")[1]) <= sent:
                        continue
                    yield _sse(ev_id, ev, data)
            finally:
                bus.unsubscribe(q)

        return Response(stream_with_context(gen()), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return app
