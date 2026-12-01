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

LOCAL_HOSTS = {"127.0.0.1", "localhost"}
TOKEN_PLACEHOLDER = "%%NEU_MUTATION_TOKEN%%"
KEEPALIVE_SECONDS = 20.0
CSP = ("default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")


def _sse(event_id: str, event: str, data) -> str:
    return f"id: {event_id}\nevent: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def create_app(runtime: Runtime, *, ui_dir: Path | str, token: str | None = None) -> Flask:
    ui_dir = Path(ui_dir).resolve()
    app = Flask(__name__, static_folder=None)
    app.config["NEU_TOKEN"] = token or secrets.token_hex(32)
    app.json.ensure_ascii = False
    rt = runtime

    def err(status: int, code: str, message: str, details=None):
        resp = jsonify(error=message, code=code, details=details or {})
        resp.status_code = status
        return resp

    def host_ok(value: str | None, *, same_port: bool) -> bool:
        if not value:
            return True
        parts = urlsplit(value if "://" in value else "http://" + value)
        if (parts.hostname or "").lower() not in LOCAL_HOSTS:
            return False
        if same_port:
            server_port = urlsplit("http://" + (request.host or "")).port
            return parts.port == server_port
        return True

    @app.before_request
    def guard():
        if not host_ok(request.host, same_port=False):
            return err(403, "foreign_host", "Host không phải máy này.")
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            sent = request.headers.get("X-NEU-Token", "")
            if not hmac.compare_digest(sent.encode(), app.config["NEU_TOKEN"].encode()):
                return err(403, "invalid_token", "Phiên server đã khởi động lại hoặc thiếu token. Tải lại trang (F5).")
            for header in ("Origin", "Referer"):
                if not host_ok(request.headers.get(header), same_port=True):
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
            return err(e.code or 500, "http_error", e.description or "Lỗi HTTP.")
        app.logger.exception("lỗi không lường trước: %s", e)
        return err(500, "internal_error", f"Lỗi nội bộ ({type(e).__name__}).")

    def body() -> dict:
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ApiError(400, "invalid_body", "Body phải là JSON object.")
        return data

    @app.get("/")
    def index():
        html = (ui_dir / "index.html").read_text(encoding="utf-8").replace(TOKEN_PLACEHOLDER, app.config["NEU_TOKEN"])
        return Response(html, mimetype="text/html", headers={"Cache-Control": "no-store"})

    @app.get("/<path:filename>")
    def ui_file(filename: str):
        if filename.startswith("api/") or filename == "index.html":
            return err(404, "not_found", "Không có đường dẫn này.")
        resp = send_from_directory(ui_dir, filename)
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
        return jsonify(classes=rt.classes_view(), catalog_types=rt.catalog_types())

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
        b = request.get_json(silent=True) or {}
        if not isinstance(b, dict):
            raise ApiError(400, "invalid_body", "Body phải là JSON object.")
        return jsonify(ok=True, **rt.resolve_unconfirmed(item_id, b))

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
        return jsonify(rt.precheck(body()))

    @app.post("/api/actions/register")
    def register():
        return jsonify(ok=True, **rt.register(body()))

    @app.post("/api/actions/drop")
    def drop():
        return jsonify(ok=True, **rt.drop(body()))

    @app.post("/api/actions/swap")
    def swap():
        return jsonify(ok=True, **rt.swap(body()))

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
        q = bus.subscribe()

        def gen():
            try:
                yield "retry: 2000\n\n"
                yield _sse(bus.next_id(), "ping", {"server_time": time.time()})
                backlog = bus.since(last_id)
                sent = 0
                if backlog is None:
                    yield _sse(bus.next_id(), "stream_gap", {"reason": "restart_or_overflow"})
                else:
                    for ev_id, ev, data in backlog:
                        sent = max(sent, int(ev_id.split(":")[1]))
                        yield _sse(ev_id, ev, data)
                while not rt._stopping.is_set():
                    if getattr(q, "overflow", False):
                        yield _sse(bus.next_id(), "stream_gap", {"reason": "restart_or_overflow"})
                        return
                    try:
                        ev_id, ev, data = q.get(timeout=KEEPALIVE_SECONDS)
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
