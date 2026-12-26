from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from neu import adapter, schedule
from neu.auth import AuthLocked, AuthRejected
from neu.engine import ApiError, _num
from neu.engine.budget import PRIO_CATALOG, PRIO_READBACK
from neu.engine.eligibility import class_details
from neu.portal import PortalError, PortalSession

log = logging.getLogger("neu.runtime")


class CatalogMixin:
    def refresh_catalog(self) -> list[dict]:
        with self.lock:
            session = self._require_session()
            context = self.read_context()
            sem = self.semester()
        program, key = context[1:3]
        if not sem or not program:
            raise ApiError(409, "setup_incomplete", "Chọn chương trình học và học kỳ trước khi kéo danh mục.")
        with self._catalog_lock:
            with self.lock:
                if context != self.read_context() or self._stopping.is_set():
                    return self.catalog_types()
                self._missing_reg_checked.clear()
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="catalog") as pool:
                list(pool.map(lambda t: self._refresh_type(context, sem, t["code"]), adapter.CATALOG_TYPES))
            self._sync_missing_registered_classes(session, program, key, context)
        with self.lock:
            result = self.catalog_types()
            if context == self.read_context():
                self._publish_plan()
                self.publish("catalog", {"catalog_types": result})
            return result

    def _sync_missing_registered_classes(self, session: PortalSession, program: str, key: str, context: tuple) -> None:
        for r in self.store.registered(key):
            cid_course = r.get("course_id")
            with self.lock:
                if context != self.read_context() or self._stopping.is_set():
                    return
                if not cid_course or (key, cid_course) in self._missing_reg_checked:
                    continue
                has_cls = self.store.query_one("SELECT 1 AS n FROM classes WHERE semester_key=? AND course_id=? LIMIT 1",
                                               (key, cid_course))
                if has_cls:
                    self._missing_reg_checked.add((key, cid_course))
                    continue
            rtype = r.get("regist_type") or ""
            rows, _err = self.fetch_course_classes(session, program, rtype or adapter.DEFAULT_REGIST_TYPE, cid_course,
                                                   priority=PRIO_CATALOG, store_regist_type=rtype)
            with self.lock:
                if context != self.read_context() or self._stopping.is_set():
                    return
                if rows is not None:
                    self._missing_reg_checked.add((key, cid_course))
                if rows:
                    self.store.upsert_classes(key, rows)
                    for row in rows:
                        self.raw.setdefault(row["class_id"], row["raw"])

    def refresh_catalog_background(self) -> None:
        def run() -> None:
            try:
                self.refresh_catalog()
            except Exception as e:
                log.warning("làm mới danh mục nền lỗi: %s", type(e).__name__)

        with self.lock:
            thread = self._catalog_thread
            if self._stopping.is_set() or (thread and thread.is_alive()):
                return
            self._catalog_thread = threading.Thread(target=run, name="catalog-refresh", daemon=True)
            self._catalog_thread.start()

    def _refresh_type(self, context: tuple, sem: dict, code: str) -> None:
        session, program, key, _generation = context
        source = f"catalog:{code}"
        body = {adapter.P1: program, adapter.P2: code, adapter.P3: sem["year_study"], adapter.P4: sem["term_id"],
                adapter.P5: ""}
        try:
            r = session.read("POST", adapter.EP_CATALOG, json=body, priority=PRIO_CATALOG)
        except RuntimeError as e:
            with self.lock:
                if context == self.read_context() and not self._stopping.is_set():
                    self.store.record_sync(source, ok=False, semester_key=key, error=f"đăng nhập lại lỗi: {type(e).__name__}")
                    self._on_runtime_auth_failure(e)
            return
        if r.status != 200 or not r.json_ok or not isinstance(r.data, list):
            with self.lock:
                if context == self.read_context() and not self._stopping.is_set():
                    self.store.record_sync(source, ok=False, http_status=r.status, semester_key=key,
                                           error=f"HTTP {r.status} từ portal" + ("" if r.json_ok else " (không phải JSON)"))
            return
        courses = adapter.flatten_catalog(r.data, code)
        classes, failed, failed_ids = [], [], set()
        for c in courses:
            if self._stopping.is_set() or context != self.read_context():
                return
            rows, err = self.fetch_course_classes(session, program, code, c["study_unit"])
            if rows is None:
                failed.append(f"{c['study_unit']}: {err}")
                failed_ids.add(c["study_unit"])
                continue
            classes.extend(rows)
        with self.lock:
            if self._stopping.is_set() or context != self.read_context():
                return
            for i, row in enumerate(classes):
                cid = row["class_id"]
                sample = self.seats.get(cid)
                if not sample:
                    continue
                if sample["updated_at"] > row["updated_at"]:
                    classes[i] = self.store.class_row(key, cid, code) or row
                else:
                    self.raw[cid] = row["raw"]
            self.store.replace_catalog_type(key, code, [{
                "course_id": c["study_unit"], "name": c["name"], "credits": _num(c["credits"]),
                "group_path": c["group_path"], "is_elective": c["is_elective"]} for c in courses], classes,
                keep_course_ids=failed_ids)
            error = f"Đọc lớp lỗi ở {len(failed)} môn ({'; '.join(failed)[:200]})" if failed else None
            self.store.record_sync(source, ok=not failed, http_status=200, row_count=len(courses), semester_key=key,
                                   error=error)

    def fetch_course_classes(self, session: PortalSession, program: str, regist_type: str, course_id: str,
                             priority: int = PRIO_CATALOG, store_regist_type: str | None = None):
        req_rtype = regist_type or adapter.DEFAULT_REGIST_TYPE
        stored_rtype = regist_type if store_regist_type is None else store_regist_type
        started = time.time()
        try:
            r = session.read("POST", adapter.EP_CLASSES,
                             json={adapter.P1: program, adapter.P2: req_rtype, adapter.P3: course_id},
                             priority=priority)
        except PortalError as e:
            return None, str(e)
        except (AuthLocked, AuthRejected, RuntimeError) as e:
            self._on_runtime_auth_failure(e)
            return None, f"đăng nhập lại lỗi: {e}"
        if r.status != 200 or not r.json_ok or not adapter.class_rows_valid(r.data):
            return None, f"HTTP {r.status}" + ("" if r.json_ok else " (không phải JSON)")
        out = []
        for row in r.data:
            slots, ok = schedule.parse(row.get(adapter.F_SCHEDULES))
            empty, current, maximum = adapter.seats_for(row)
            out.append({"class_id": adapter.class_id_of(row), "regist_type": stored_rtype,
                        "course_id": row.get(adapter.F_STUDY_UNIT) or course_id,
                        "schedule_raw": row.get(adapter.F_SCHEDULES), "slots": slots, "parse_ok": ok,
                        "professor": row.get(adapter.F_PROFESSOR), "max": maximum, "current": current,
                        "empty": empty, "raw": row, "updated_at": started})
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
        for t in adapter.CATALOG_TYPES:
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
        raw = row.get("raw") or {}
        empty, current, maximum, updated = row.get("empty"), row.get("current"), row.get("max"), row.get("updated_at")
        if live:
            empty, current, maximum, updated = live["empty"], live["current"], live["max"], live["updated_at"]
        age = round(time.time() - updated, 2) if updated else None
        return {
            "class_id": row["class_id"], "course_id": row["course_id"],
            "course_name": row.get("course_name") or raw.get(adapter.F_CLASS_NAME),
            "regist_type": row.get("regist_type") or None, "credits": self.class_credits(row),
            "group_path": row.get("group_path"), "is_elective": bool(row.get("is_elective")),
            "professor": row.get("professor"), "max": maximum, "current": current, "empty": empty,
            "updated_at": updated, "age_seconds": age, "stale": age is None or age > self.stale_after(),
            "is_registered": row["class_id"] in (registered_ids or set()),
            "is_parent_child": adapter.is_parent_or_child(raw),
            "schedule_raw": row.get("schedule_raw"), "parse_ok": bool(row.get("parse_ok")),
            "slots": row.get("slots") or [],
        }

    def classes_view(self, course_id: str | None = None, include_hidden: bool = False) -> list[dict]:
        context = self.read_context()
        session, program, key, _ = context
        if not key:
            return []
        registered = self.store.registered(key)
        reg = {r["class_id"] for r in registered}
        if include_hidden and course_id:
            rows = self.store.classes_for_course(key, course_id)
            registered_course = any(r["course_id"] == course_id for r in registered)
            has_sibling = any(r["class_id"] not in reg for r in rows)
            if registered_course and not has_sibling and session and program:
                fetched, _ = self.fetch_course_classes(session, program, adapter.DEFAULT_REGIST_TYPE, course_id,
                                                       priority=PRIO_READBACK, store_regist_type="")
                with self.lock:
                    if context != self.read_context():
                        return []
                    if fetched is None:
                        raise ApiError(502, "portal_unreachable", "Không tải được các lớp cùng môn từ portal.")
                    self.store.upsert_classes(key, [r for r in fetched if r["course_id"] == course_id])
                    rows = self.store.classes_for_course(key, course_id)
        else:
            rows = self.store.classes(key)
            if course_id:
                rows = [r for r in rows if r["course_id"] == course_id]
        return [self.class_view(r, reg) for r in rows]

    def find_class(self, class_id: str, regist_type: str | None = None) -> dict | None:
        key = self.semester_key()
        return self.store.class_row(key, class_id, regist_type) if key else None

    def _option_regist_type(self, class_id: str) -> str | None:
        key = self.semester_key()
        if not key:
            return None
        row = self.store.query_one(
            "SELECT o.regist_type FROM plan_options o JOIN plan_items p ON p.id=o.item_id"
            " WHERE p.semester_key=? AND o.class_id=? LIMIT 1", (key, class_id))
        return row["regist_type"] if row else None

    def _option_credits(self, class_id: str, course_id: str | None = None, *, semester_key: str | None = None) -> float | None:
        key = semester_key or self.semester_key()
        if not key:
            return None
        row = self.store.query_one(
            "SELECT o.credits FROM plan_options o JOIN plan_items p ON p.id=o.item_id"
            " WHERE p.semester_key=? AND o.class_id=? AND o.credits IS NOT NULL LIMIT 1", (key, class_id))
        if row:
            return _num(row["credits"])
        if course_id:
            row2 = self.store.query_one(
                "SELECT o.credits FROM plan_options o JOIN plan_items p ON p.id=o.item_id"
                " WHERE p.semester_key=? AND o.course_id=? AND o.credits IS NOT NULL LIMIT 1", (key, course_id))
            if row2:
                return _num(row2["credits"])
        return None

    def resolve_registered_class(self, class_id: str, regist_type: str | None = None) -> dict | None:
        key = self.semester_key()
        if not key or not class_id:
            return None
        cls = self.find_class(class_id, regist_type)
        reg = next((r for r in self.store.registered(key) if r["class_id"] == class_id), None)
        if not cls and not reg:
            return None
        if cls and not reg:
            return cls
        raw_reg = reg.get("raw") or {}
        if cls:
            out = dict(cls)
            if out.get("credits") is None:
                out["credits"] = _num(reg.get("credits"))
            if not out.get("course_id"):
                out["course_id"] = reg.get("course_id")
            if not out.get("course_name"):
                out["course_name"] = raw_reg.get(adapter.F_CLASS_NAME)
            out["reg_raw"] = raw_reg
            return out
        return {
            "class_id": reg["class_id"], "course_id": reg.get("course_id"),
            "course_name": raw_reg.get(adapter.F_CLASS_NAME),
            "regist_type": reg.get("regist_type") or regist_type or self._option_regist_type(class_id),
            "credits": _num(reg.get("credits")), "schedule_raw": raw_reg.get(adapter.F_SCHEDULES),
            "parse_ok": bool(reg.get("parse_ok")), "slots": reg.get("slots") or [],
            "professor": raw_reg.get(adapter.F_PROFESSOR), "raw": raw_reg, "reg_raw": raw_reg,
        }

    def registered_view(self) -> list[dict]:
        key = self.semester_key()
        if not key:
            return []
        out = []
        for r in self.store.registered(key):
            cls = self.find_class(r["class_id"], r.get("regist_type"))
            raw = r.get("raw") or {}
            base = cls or {"class_id": r["class_id"], "course_id": r.get("course_id"),
                           "course_name": raw.get(adapter.F_CLASS_NAME), "regist_type": r.get("regist_type"),
                           "credits": r.get("credits"), "schedule_raw": raw.get(adapter.F_SCHEDULES),
                           "parse_ok": r.get("parse_ok"), "slots": r.get("slots"),
                           "professor": raw.get(adapter.F_PROFESSOR), "raw": raw}
            view = self.class_view(base, {r["class_id"]})
            if r.get("credits") is not None:
                view["credits"] = _num(r.get("credits"))
            view["regist_type"] = r.get("regist_type") or (cls.get("regist_type") or None if cls else None)
            view["is_parent_child"] = view["is_parent_child"] or adapter.is_parent_or_child(raw)
            view["can_delete"] = adapter.row_allows(raw, adapter.F_ROW_DELETE)
            view["can_transfer"] = adapter.row_allows(raw, adapter.F_ROW_TRANSFER)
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
        with self.lock:
            return self._apply_seat_round(results, due, ts=ts, publish=publish)

    def _apply_seat_round(self, results, due, *, ts: float, publish: bool) -> list[dict]:
        key = self.semester_key()
        batch, changed_rows, openings = [], [], []
        details_changed = False
        plan_ids = self.plan_class_ids()
        for (_course_id, rtype), (rows, _err) in zip(due, results, strict=True):
            if rows is None:
                continue
            for row in rows:
                cid = row["class_id"]
                prev = self.seats.get(cid)
                if prev is not None and ts < prev["updated_at"]:
                    continue
                stored = self.store.class_row(key, cid, row["regist_type"]) if key else None
                if stored and ts < (stored["updated_at"] or 0):
                    continue
                if prev is not None and (prev["empty"], prev["current"]) != (row["empty"], row["current"]):
                    self.full_marks.pop(cid, None)
                self.seats[cid] = {"empty": row["empty"], "current": row["current"], "max": row["max"], "updated_at": ts}
                self.raw[cid] = row["raw"]
                batch.append({"class_id": cid, "regist_type": rtype, "empty": row["empty"],
                              "current": row["current"], "max": row["max"]})
                changed = stored is None or class_details(stored) != class_details(row)
                counts_changed = prev is None or any(prev[k] != row[k] for k in ("empty", "current", "max"))
                details_changed |= changed
                if changed or counts_changed:
                    changed_rows.append({**row, "updated_at": ts})
                    if prev is not None and counts_changed:
                        self.store.record_seat_event(cid, key, prev["empty"], row["empty"], ts)
                    if (row["empty"] or 0) > 0 and (prev is None or not prev["empty"]) and cid in plan_ids:
                        openings.append(row)
        if changed_rows and key:
            self.store.upsert_classes(key, changed_rows)
            if details_changed:
                self.reopen_structural_stops()
                self._publish_plan()
                self.publish("catalog", {"catalog_types": self.catalog_types()})
        if publish:
            self.publish_seat_batch(batch, ts=ts)
        self.on_seats(openings)
        for row in openings:
            self.notifier.notify("seat_open", f"Có ghế: {row['class_id']}", f"Còn {row['empty']}/{row['max']} chỗ.")
        return batch

    def publish_seat_batch(self, batch: list[dict], ts: float | None = None) -> None:
        if batch:
            self.publish("seat_batch", {"updated_at": ts or time.time(), "classes": batch})
        self._check_circuit()
        self.publish("health", self.health_view())

    def on_seats(self, openings: list[dict]) -> None:
        self.decider.kick()

    def apply_registered(self, snap) -> tuple[set[str], bool]:
        key = snap.context[2]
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
        return before, changed_items

    def finish_registered(self, snap, before: set[str], changed_items: bool) -> None:
        with self.lock:
            if self.registered_sync.last is not snap or snap.context != self.registered_context():
                return
            if before != snap.ids or changed_items:
                self._emit_plan()
            self.publish("registered", {"registered": self.registered_view(), "registered_sync": self.registered_sync_view()})
            self.on_registered_changed(before, snap.ids)
            self._sync_missing_registered_background(self.session, snap.context[1], snap.context[2])

    def _sync_missing_registered_background(self, session: PortalSession, program: str, key: str) -> None:
        context = self.read_context()
        if self._stopping.is_set() or (self._missing_reg_thread and self._missing_reg_thread.is_alive()):
            return

        def run() -> None:
            try:
                with self._catalog_lock:
                    self._sync_missing_registered_classes(session, program, key, context)
            except Exception as e:
                log.warning("đọc lớp theo StudyUnitID lỗi: %s", type(e).__name__)

        self._missing_reg_thread = threading.Thread(target=run, name="catalog-missing", daemon=True)
        self._missing_reg_thread.start()

    def on_registered_changed(self, before: set[str], after: set[str]) -> None:
        if before != after:
            self.reopen_structural_stops()
        self.check_credit_cap_transition()
        self.decider.kick()

    def sync_registered(self) -> dict:
        snap = self.registered_sync.read_now()
        if snap.valid:
            self.reconcile_tick(wait=True)
        else:
            self.publish("registered", {"registered": self.registered_view(), "registered_sync": self.registered_sync_view()})
        return {"registered_sync": self.registered_sync_view()}
