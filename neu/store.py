from __future__ import annotations

import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
import uuid
import weakref
from contextlib import contextmanager
from pathlib import Path

from neu.statefiles import _replace_with_retry, atomic_write_json, quarantine_corrupt_file

log = logging.getLogger("neu.store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_state (
  source TEXT PRIMARY KEY, last_attempt_at REAL, last_success_at REAL, http_status INTEGER,
  row_count INTEGER, valid INTEGER NOT NULL DEFAULT 0, semester_key TEXT, last_error TEXT);
CREATE TABLE IF NOT EXISTS courses (
  course_id TEXT NOT NULL, regist_type TEXT NOT NULL, semester_key TEXT NOT NULL, name TEXT,
  credits REAL, group_path TEXT, is_elective INTEGER NOT NULL DEFAULT 0, fetched_at REAL,
  PRIMARY KEY (course_id, regist_type, semester_key));
CREATE TABLE IF NOT EXISTS classes (
  class_id TEXT NOT NULL, regist_type TEXT NOT NULL, semester_key TEXT NOT NULL, course_id TEXT NOT NULL,
  schedule_raw TEXT, slots TEXT NOT NULL DEFAULT '[]', parse_ok INTEGER NOT NULL DEFAULT 0, professor TEXT,
  max INTEGER, current INTEGER, empty INTEGER, raw TEXT NOT NULL DEFAULT '{}', updated_at REAL,
  PRIMARY KEY (class_id, regist_type, semester_key));
CREATE INDEX IF NOT EXISTS classes_course ON classes(course_id, regist_type, semester_key);
CREATE TABLE IF NOT EXISTS plan_items (
  id TEXT PRIMARY KEY, semester_key TEXT NOT NULL, position INTEGER NOT NULL, mode TEXT NOT NULL DEFAULT 'auto',
  upgrade_same INTEGER NOT NULL DEFAULT 1, upgrade_cross INTEGER NOT NULL DEFAULT 1,
  state TEXT NOT NULL DEFAULT 'waiting', stop_reason TEXT, held_class_id TEXT, held_rank INTEGER,
  created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS plan_options (
  item_id TEXT NOT NULL REFERENCES plan_items(id) ON DELETE CASCADE, rank INTEGER NOT NULL,
  class_id TEXT NOT NULL, course_id TEXT NOT NULL, regist_type TEXT NOT NULL, credits REAL, stopped_reason TEXT,
  tried_after_unknown INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (item_id, rank));
CREATE TABLE IF NOT EXISTS registered (
  class_id TEXT NOT NULL, semester_key TEXT NOT NULL, course_id TEXT, regist_type TEXT, credits REAL,
  slots TEXT NOT NULL DEFAULT '[]', parse_ok INTEGER NOT NULL DEFAULT 0, raw TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (class_id, semester_key));
CREATE TABLE IF NOT EXISTS attempts (
  attempt_id TEXT PRIMARY KEY, parent_attempt_id TEXT, item_id TEXT, class_id TEXT, course_id TEXT,
  regist_type TEXT, action TEXT NOT NULL, trigger TEXT NOT NULL, intent_at REAL NOT NULL, fired_at REAL,
  outcome TEXT, outcome_at REAL, reconciled INTEGER NOT NULL DEFAULT 0, reason TEXT, http_status INTEGER,
  latency_ms INTEGER, turn_id TEXT, semester_key TEXT, response TEXT,
  old_class_id TEXT, program_id TEXT, swap_target_class_id TEXT, rollback_credits REAL);
CREATE INDEX IF NOT EXISTS attempts_open ON attempts(outcome);
CREATE TABLE IF NOT EXISTS seat_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, class_id TEXT NOT NULL, semester_key TEXT,
  prev INTEGER, empty INTEGER);
CREATE TABLE IF NOT EXISTS evidence (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL);
"""

BOOL_COLS = {"upgrade_same", "upgrade_cross", "parse_ok", "valid", "reconciled", "is_elective", "tried_after_unknown"}
JSON_COLS = {"slots", "raw"}


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    out = {}
    for k in r.keys():
        v = r[k]
        if k in BOOL_COLS and v is not None:
            v = bool(v)
        elif k in JSON_COLS and isinstance(v, str):
            v = json.loads(v)
        out[k] = v
    return out


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class StoreCorrupt(RuntimeError):
    pass


class Store:
    def __init__(self, data_dir: Path | str, *, on_corrupt=None, keep_seat_events: int = 50_000,
                 keep_evidence: int = 5_000, prune_every: int = 500):
        self._keep = {"seat_events": int(keep_seat_events), "evidence": int(keep_evidence)}
        self._prune_every = max(1, int(prune_every))
        self._inserted = {"seat_events": 0, "evidence": 0}
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "neu.db"
        self.backups = (self.data_dir / "neu.db.bak1", self.data_dir / "neu.db.bak2")
        self.frozen_marker = self.data_dir / "backups.frozen"
        self._on_corrupt = on_corrupt
        self._wlock = threading.RLock()
        self._local = threading.local()
        self._readers: list[tuple[weakref.ref, sqlite3.Connection]] = []
        self._readers_lock = threading.Lock()
        self.corruption: dict | None = None
        self._closed = False
        self._open()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=5.0, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _quick_check(self) -> str | None:
        try:
            conn = sqlite3.connect(str(self.path), timeout=5.0)
            try:
                rows = conn.execute("PRAGMA quick_check").fetchall()
            finally:
                conn.close()
        except sqlite3.DatabaseError as e:
            if getattr(e, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                return "SQLite không đọc được cấu trúc dữ liệu"
            raise
        result = "; ".join(str(r[0]) for r in rows)
        return None if result == "ok" else result

    def _open(self) -> None:
        if self.path.exists():
            problem = self._quick_check()
            if problem:
                self._quarantine(problem)
        self._w = self._connect()
        try:
            self._w.executescript(SCHEMA)
            cols = {r[1] for r in self._w.execute("PRAGMA table_info(plan_options)")}
            if "credits" not in cols:
                self._w.execute("ALTER TABLE plan_options ADD COLUMN credits REAL")
            cols = {r[1] for r in self._w.execute("PRAGMA table_info(attempts)")}
            for column in ("old_class_id", "program_id", "swap_target_class_id"):
                if column not in cols:
                    self._w.execute(f"ALTER TABLE attempts ADD COLUMN {column} TEXT")
            if "rollback_credits" not in cols:
                self._w.execute("ALTER TABLE attempts ADD COLUMN rollback_credits REAL")
            self.prune()
            self.backup()
        except BaseException:
            self._w.close()
            raise

    def prune(self) -> None:
        for table in self._keep:
            self._prune_table(table)

    def _prune_table(self, table: str) -> None:
        with self.tx() as c:
            c.execute(f"DELETE FROM {table} WHERE id <= (SELECT COALESCE(MAX(id), 0) FROM {table}) - ?",
                      (self._keep[table],))

    def _note_insert(self, table: str) -> None:
        with self._wlock:
            self._inserted[table] += 1
            due = self._inserted[table] % self._prune_every == 0
        if due:
            self._prune_table(table)

    def _quarantine(self, problem: str) -> None:
        log.error("DB HỎNG (%s): %s", self.path, problem)
        atomic_write_json(self.frozen_marker, {"ts": time.time(), "problem": problem})
        moved = str(quarantine_corrupt_file(self.path))
        for suffix in ("-wal", "-shm"):
            side = Path(str(self.path) + suffix)
            if side.exists():
                try:
                    quarantine_corrupt_file(side)
                except OSError as e:
                    log.error("không cách ly được %s: %s", side, e)
        self.corruption = {"problem": problem, "moved_to": moved, "ts": time.time()}
        if self._on_corrupt:
            self._on_corrupt(self.corruption)

    def backups_frozen(self) -> bool:
        return self.frozen_marker.exists()

    def unfreeze_backups(self) -> None:
        try:
            self.frozen_marker.unlink()
        except FileNotFoundError:
            pass

    def backup(self) -> bool:
        with self._wlock:
            if self.backups_frozen():
                return False
            b1, b2 = self.backups
            fd, tmp = tempfile.mkstemp(prefix="neu.db.bak.", suffix=".tmp", dir=self.data_dir)
            os.close(fd)
            try:
                dst = sqlite3.connect(tmp)
                try:
                    self._w.backup(dst)
                finally:
                    dst.close()
                if b1.exists():
                    _replace_with_retry(str(b1), b2)
                _replace_with_retry(tmp, b1)
            finally:
                Path(tmp).unlink(missing_ok=True)
        return True

    def close(self) -> None:
        self._closed = True
        with self._readers_lock:
            for _ref, c in self._readers:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._readers.clear()
        with self._wlock:
            self._w.close()

    def _prune_readers(self) -> None:
        alive = []
        for ref, conn in self._readers:
            thread = ref()
            if thread is not None and thread.is_alive():
                alive.append((ref, conn))
                continue
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._readers = alive

    def reader_count(self) -> int:
        with self._readers_lock:
            return len(self._readers)

    def _reader(self) -> sqlite3.Connection:
        if self._closed:
            raise StoreCorrupt("store đã đóng")
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect()
            with self._readers_lock:
                if self._closed:
                    conn.close()
                    raise StoreCorrupt("store đã đóng")
                self._prune_readers()
                self._readers.append((weakref.ref(threading.current_thread()), conn))
                self._local.conn = conn
        return conn

    @contextmanager
    def _read_transaction(self):
        conn = self._reader()
        conn.execute("BEGIN")
        try:
            yield
        finally:
            conn.execute("ROLLBACK")

    def query(self, sql: str, params=()) -> list[dict]:
        return [_row(r) for r in self._reader().execute(sql, params).fetchall()]

    def query_one(self, sql: str, params=()) -> dict | None:
        return _row(self._reader().execute(sql, params).fetchone())

    @contextmanager
    def tx(self):
        with self._wlock:
            if self._closed:
                raise StoreCorrupt("store đã đóng")
            self._w.execute("BEGIN IMMEDIATE")
            try:
                yield self._w
            except BaseException:
                self._w.execute("ROLLBACK")
                raise
            self._w.execute("COMMIT")

    def execute(self, sql: str, params=()) -> None:
        with self.tx() as c:
            c.execute(sql, params)

    def get_setting(self, key: str, default=None):
        row = self.query_one("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value) -> None:
        self.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, json.dumps(value, ensure_ascii=False)))

    def delete_setting(self, key: str) -> None:
        self.execute("DELETE FROM settings WHERE key=?", (key,))

    def record_sync(self, source: str, *, ok: bool, http_status: int | None = None, row_count: int | None = None,
                    semester_key: str | None = None, error: str | None = None, ts: float | None = None) -> dict:
        ts = time.time() if ts is None else ts
        with self.tx() as c:
            c.execute(
                "INSERT INTO sync_state(source, last_attempt_at, last_success_at, http_status, row_count, valid,"
                " semester_key, last_error) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(source) DO UPDATE SET"
                " last_attempt_at=excluded.last_attempt_at,"
                " last_success_at=COALESCE(excluded.last_success_at, CASE WHEN sync_state.semester_key"
                " IS excluded.semester_key THEN sync_state.last_success_at END),"
                " http_status=excluded.http_status, row_count=excluded.row_count, valid=excluded.valid,"
                " semester_key=excluded.semester_key, last_error=excluded.last_error",
                (source, ts, ts if ok else None, http_status, row_count, 1 if ok else 0, semester_key, error))
        return self.get_sync(source)

    def get_sync(self, source: str) -> dict | None:
        return self.query_one("SELECT * FROM sync_state WHERE source=?", (source,))

    def replace_catalog_type(self, semester_key: str, regist_type: str, courses: list[dict], classes: list[dict],
                             keep_course_ids: set[str] | None = None) -> None:
        now = time.time()
        kept = set(keep_course_ids or ())
        with self.tx() as c:
            c.execute("DELETE FROM courses WHERE semester_key=? AND regist_type=?", (semester_key, regist_type))
            if kept:
                existing = {r[0] for r in c.execute(
                    "SELECT DISTINCT course_id FROM classes WHERE semester_key=? AND regist_type=?",
                    (semester_key, regist_type))}
                c.executemany("DELETE FROM classes WHERE semester_key=? AND regist_type=? AND course_id=?",
                              [(semester_key, regist_type, cid) for cid in existing - kept])
            else:
                c.execute("DELETE FROM classes WHERE semester_key=? AND regist_type=?", (semester_key, regist_type))
            c.executemany(
                "INSERT OR REPLACE INTO courses(course_id, regist_type, semester_key, name, credits, group_path,"
                " is_elective, fetched_at) VALUES(?,?,?,?,?,?,?,?)",
                [(x["course_id"], regist_type, semester_key, x.get("name"), x.get("credits"), x.get("group_path"),
                  1 if x.get("is_elective") else 0, now) for x in courses])
            c.executemany(
                "INSERT OR REPLACE INTO classes(class_id, regist_type, semester_key, course_id, schedule_raw, slots,"
                " parse_ok, professor, max, current, empty, raw, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(x["class_id"], regist_type, semester_key, x["course_id"], x.get("schedule_raw"),
                  json.dumps(x.get("slots") or []), 1 if x.get("parse_ok") else 0, x.get("professor"), x.get("max"),
                  x.get("current"), x.get("empty"), json.dumps(x.get("raw") or {}, ensure_ascii=False),
                  x.get("updated_at", now)) for x in classes])

    def upsert_classes(self, semester_key: str, rows: list[dict]) -> None:
        with self.tx() as c:
            c.executemany(
                "INSERT INTO classes(class_id, regist_type, semester_key, course_id, schedule_raw, slots, parse_ok,"
                " professor, max, current, empty, raw, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(class_id, regist_type, semester_key) DO UPDATE SET course_id=excluded.course_id,"
                " schedule_raw=excluded.schedule_raw,"
                " slots=excluded.slots, parse_ok=excluded.parse_ok, professor=excluded.professor, max=excluded.max,"
                " current=excluded.current, empty=excluded.empty, raw=excluded.raw, updated_at=excluded.updated_at",
                [(x["class_id"], x["regist_type"], semester_key, x["course_id"], x.get("schedule_raw"),
                  json.dumps(x.get("slots") or []), 1 if x.get("parse_ok") else 0, x.get("professor"), x.get("max"),
                  x.get("current"), x.get("empty"), json.dumps(x.get("raw") or {}, ensure_ascii=False),
                  x.get("updated_at")) for x in rows])

    def courses(self, semester_key: str) -> list[dict]:
        return self.query("SELECT * FROM courses WHERE semester_key=? ORDER BY regist_type, course_id", (semester_key,))

    def classes(self, semester_key: str) -> list[dict]:
        return self.query(
            "SELECT k.*, c.name AS course_name, c.credits AS credits, c.group_path AS group_path,"
            " c.is_elective AS is_elective FROM classes k LEFT JOIN courses c ON c.course_id=k.course_id"
            " AND c.regist_type=k.regist_type AND c.semester_key=k.semester_key WHERE k.semester_key=? AND k.regist_type!=''"
            " ORDER BY k.course_id, k.class_id", (semester_key,))

    def classes_for_course(self, semester_key: str, course_id: str) -> list[dict]:
        rows = self.query(
            "SELECT k.*, c.name AS course_name, c.credits AS credits, c.group_path AS group_path,"
            " c.is_elective AS is_elective FROM classes k LEFT JOIN courses c ON c.course_id=k.course_id"
            " AND c.regist_type=k.regist_type AND c.semester_key=k.semester_key"
            " WHERE k.semester_key=? AND k.course_id=?"
            " ORDER BY (k.regist_type=''), k.class_id, k.regist_type", (semester_key, course_id))
        unique = {}
        for row in rows:
            unique.setdefault(row["class_id"], row)
        return list(unique.values())

    def class_row(self, semester_key: str, class_id: str, regist_type: str | None = None) -> dict | None:
        sql = ("SELECT k.*, c.name AS course_name, c.credits AS credits, c.group_path AS group_path,"
               " c.is_elective AS is_elective FROM classes k LEFT JOIN courses c ON c.course_id=k.course_id"
               " AND c.regist_type=k.regist_type AND c.semester_key=k.semester_key"
               " WHERE k.semester_key=? AND k.class_id=?")
        params: tuple = (semester_key, class_id)
        if regist_type:
            sql += " AND k.regist_type=?"
            params += (regist_type,)
        return self.query_one(sql + " ORDER BY (k.regist_type = '') ASC LIMIT 1", params)

    def record_seat_event(self, class_id: str, semester_key: str, prev, empty, ts: float | None = None) -> None:
        self.execute("INSERT INTO seat_events(ts, class_id, semester_key, prev, empty) VALUES(?,?,?,?,?)",
                     (time.time() if ts is None else ts, class_id, semester_key, prev, empty))
        self._note_insert("seat_events")

    def plan_items(self, semester_key: str | None = None) -> list[dict]:
        with self._read_transaction():
            if semester_key is None:
                items = self.query("SELECT * FROM plan_items ORDER BY semester_key, position")
                opts = self.query("SELECT * FROM plan_options ORDER BY item_id, rank")
            else:
                items = self.query("SELECT * FROM plan_items WHERE semester_key=? ORDER BY position", (semester_key,))
                opts = self.query("SELECT o.* FROM plan_options o JOIN plan_items p ON p.id=o.item_id"
                                  " WHERE p.semester_key=? ORDER BY o.item_id, o.rank", (semester_key,))
        by_item: dict[str, list] = {}
        for o in opts:
            by_item.setdefault(o["item_id"], []).append(o)
        for it in items:
            it["options"] = by_item.get(it["id"], [])
        return items

    def plan_item(self, item_id: str) -> dict | None:
        with self._read_transaction():
            it = self.query_one("SELECT * FROM plan_items WHERE id=?", (item_id,))
            if it:
                it["options"] = self.query("SELECT * FROM plan_options WHERE item_id=? ORDER BY rank", (item_id,))
        return it

    def insert_plan_item(self, item: dict, options: list[dict]) -> None:
        now = time.time()
        with self.tx() as c:
            c.execute(
                "INSERT INTO plan_items(id, semester_key, position, mode, upgrade_same, upgrade_cross, state,"
                " stop_reason, held_class_id, held_rank, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (item["id"], item["semester_key"], item["position"], item.get("mode", "auto"),
                 1 if item.get("upgrade_same", True) else 0, 1 if item.get("upgrade_cross", True) else 0,
                 item.get("state", "waiting"), item.get("stop_reason"), item.get("held_class_id"),
                 item.get("held_rank"), now, now))
            self._write_options(c, item["id"], options)

    @staticmethod
    def _write_options(c, item_id: str, options: list[dict]) -> None:
        c.execute("DELETE FROM plan_options WHERE item_id=?", (item_id,))
        c.executemany(
            "INSERT INTO plan_options(item_id, rank, class_id, course_id, regist_type, credits, stopped_reason,"
            " tried_after_unknown) VALUES(?,?,?,?,?,?,?,?)",
            [(item_id, rank, o["class_id"], o["course_id"], o["regist_type"], o.get("credits"), o.get("stopped_reason"),
              1 if o.get("tried_after_unknown") else 0) for rank, o in enumerate(options)])

    def replace_options(self, item_id: str, options: list[dict]) -> None:
        self.update_item(item_id, options=options)

    ITEM_FIELDS = frozenset({"position", "mode", "upgrade_same", "upgrade_cross", "state", "stop_reason",
                             "held_class_id", "held_rank", "semester_key"})

    def update_item(self, item_id: str, *, options: list[dict] | None = None, **fields) -> None:
        bad = set(fields) - self.ITEM_FIELDS
        if bad:
            raise ValueError(f"cột không hợp lệ: {bad}")
        if not fields and options is None:
            return
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = [(1 if v else 0) if k in BOOL_COLS else v for k, v in fields.items()]
        with self.tx() as c:
            if options is not None:
                self._write_options(c, item_id, options)
            c.execute(f"UPDATE plan_items SET {cols} WHERE id=?", (*vals, item_id))

    def update_option(self, item_id: str, rank: int, **fields) -> None:
        allowed = {"stopped_reason", "tried_after_unknown"}
        if set(fields) - allowed or not fields:
            raise ValueError("cột không hợp lệ")
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = [(1 if v else 0) if k in BOOL_COLS else v for k, v in fields.items()]
        self.execute(f"UPDATE plan_options SET {cols} WHERE item_id=? AND rank=?", (*vals, item_id, rank))

    def delete_item(self, item_id: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM plan_items WHERE id=?", (item_id,))

    def reorder(self, semester_key: str, ordered_ids: list[str]) -> None:
        with self.tx() as c:
            for pos, item_id in enumerate(ordered_ids):
                c.execute("UPDATE plan_items SET position=? WHERE id=? AND semester_key=?", (pos, item_id, semester_key))

    def clear_portal_cache(self) -> None:
        with self.tx() as c:
            for table in ("registered", "classes", "courses", "sync_state"):
                c.execute(f"DELETE FROM {table}")

    def replace_registered(self, semester_key: str, rows: list[dict]) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM registered WHERE semester_key=?", (semester_key,))
            c.executemany(
                "INSERT OR REPLACE INTO registered(class_id, semester_key, course_id, regist_type, credits, slots,"
                " parse_ok, raw) VALUES(?,?,?,?,?,?,?,?)",
                [(r["class_id"], semester_key, r.get("course_id"), r.get("regist_type"), r.get("credits"),
                  json.dumps(r.get("slots") or []), 1 if r.get("parse_ok") else 0,
                  json.dumps(r.get("raw") or {}, ensure_ascii=False)) for r in rows])

    def registered(self, semester_key: str) -> list[dict]:
        return self.query("SELECT * FROM registered WHERE semester_key=? ORDER BY class_id", (semester_key,))

    ATTEMPT_FIELDS = ("attempt_id", "parent_attempt_id", "item_id", "class_id", "course_id", "regist_type", "action",
                      "trigger", "intent_at", "fired_at", "outcome", "outcome_at", "reconciled", "reason",
                      "http_status", "latency_ms", "turn_id", "semester_key", "response",
                      "old_class_id", "program_id", "swap_target_class_id", "rollback_credits")

    def insert_attempt(self, a: dict) -> None:
        cols = [k for k in self.ATTEMPT_FIELDS if k in a]
        vals = [(1 if a[k] else 0) if k in BOOL_COLS else a[k] for k in cols]
        self.execute(f"INSERT INTO attempts({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})", vals)

    def update_attempt(self, attempt_id: str, **fields) -> None:
        bad = set(fields) - set(self.ATTEMPT_FIELDS)
        if bad or not fields:
            raise ValueError(f"cột không hợp lệ: {bad}")
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = [(1 if v else 0) if k in BOOL_COLS else v for k, v in fields.items()]
        with self.tx() as c:
            if fields.get("outcome") == "unconfirmed":
                c.execute("UPDATE plan_items SET state='unconfirmed', stop_reason=?"
                          " WHERE id=(SELECT item_id FROM attempts WHERE attempt_id=?) AND state!='unconfirmed'",
                          ("Có lệnh ghi chưa rõ kết quả; mục bị khóa tới khi đối soát xong.", attempt_id))
            c.execute(f"UPDATE attempts SET {cols} WHERE attempt_id=?", (*vals, attempt_id))

    def attempt(self, attempt_id: str) -> dict | None:
        return self.query_one("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,))

    def attempts(self, *, outcome: str | None = None, action: str | None = None, item_id: str | None = None,
                 limit: int = 500, open_only: bool = False) -> list[dict]:
        where, params = [], []
        if open_only:
            where.append("outcome IS NULL")
        elif outcome:
            where.append("outcome=?")
            params.append(outcome)
        if action:
            where.append("action=?")
            params.append(action)
        if item_id:
            where.append("item_id=?")
            params.append(item_id)
        sql = "SELECT * FROM attempts" + (" WHERE " + " AND ".join(where) if where else "")
        return self.query(sql + " ORDER BY intent_at DESC LIMIT ?", (*params, int(limit)))

    def record_evidence(self, kind: str, payload) -> None:
        self.execute("INSERT INTO evidence(ts, kind, payload) VALUES(?,?,?)",
                     (time.time(), kind, json.dumps(payload, ensure_ascii=False, default=str)))
        self._note_insert("evidence")

    def evidence(self, kind: str | None = None) -> list[dict]:
        rows = self.query("SELECT * FROM evidence" + (" WHERE kind=?" if kind else "") + " ORDER BY id",
                          (kind,) if kind else ())
        for r in rows:
            r["payload"] = json.loads(r["payload"])
        return rows
