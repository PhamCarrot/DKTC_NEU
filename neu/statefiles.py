from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("neu.statefiles")

ROOT = Path(__file__).resolve().parent.parent
ALERTS_STATE = ROOT / "state" / "_alerts.json"
MAX_ALERTS = 50

_ALERT_LOCK = threading.RLock()
_APPEND_LOCKS_GUARD = threading.Lock()
_APPEND_LOCKS: dict[str, threading.Lock] = {}


def _append_lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _APPEND_LOCKS_GUARD:
        lock = _APPEND_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _APPEND_LOCKS[key] = lock
        return lock


def _replace_with_retry(tmpname: str, path: Path) -> None:
    replace_error = None
    for attempt in range(40):
        try:
            os.replace(tmpname, path)
            return
        except PermissionError as e:
            replace_error = e
            time.sleep(min(0.05, 0.002 * (attempt + 1)))
    raise replace_error


def atomic_write_text(path: Path | str, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmpname = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmpname, path)
    except BaseException:
        try:
            os.unlink(tmpname)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path | str, data: Any, *, indent: int | None = None) -> None:
    suffix = "\n" if indent is not None else ""
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=indent) + suffix)


def atomic_append_text(path: Path | str, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    lock = _append_lock_for(path)
    with lock:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError(f"append write to {path} made no progress")
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_append_json(path: Path | str, data: Any) -> None:
    atomic_append_text(path, json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")


def read_text_retry(path: Path | str, *, attempts: int = 30) -> str:
    path = Path(path)
    attempts = max(1, attempts)
    for attempt in range(attempts):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(min(0.025, 0.001 * (attempt + 1)))
    raise AssertionError("unreachable")


def quarantine_corrupt_file(path: Path | str, quarantine_dir: Path | str | None = None) -> Path:
    path = Path(path)
    target_dir = Path(quarantine_dir) if quarantine_dir is not None else path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    for n in range(100):
        suffix = f".corrupt-{stamp}" + (f"-{n}" if n else "")
        candidate = target_dir / f"{path.name}{suffix}"
        if not candidate.exists():
            _replace_with_retry(str(path), candidate)
            return candidate
    raise RuntimeError(f"cannot quarantine {path}: too many timestamp collisions")


def load_alerts(path: Path | str | None = None) -> list[dict]:
    path = Path(path) if path is not None else Path(ALERTS_STATE)
    if not path.exists():
        return []
    try:
        data = json.loads(read_text_retry(path))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
        log.error("ALERT STATE CORRUPT/UNREADABLE: %s — %s", path, e)
        try:
            backup = quarantine_corrupt_file(path)
            log.error("corrupt alert state quarantined at %s", backup)
        except Exception as qe:
            log.error("failed to quarantine corrupt alert state %s: %s", path, qe)
        return []
    if not isinstance(data, list):
        return []
    return [a for a in data if isinstance(a, dict)]


def _trim_alerts(alerts: list[dict]) -> list[dict]:
    excess = len(alerts) - MAX_ALERTS
    if excess <= 0:
        return alerts
    kept = []
    for a in alerts:
        if excess > 0 and (a.get("details") or {}).get("dismissible", True):
            excess -= 1
            continue
        kept.append(a)
    return kept[-MAX_ALERTS:]


def record_alert(alert_id: str, severity: str, message: str, details: dict | None = None,
                 path: Path | str | None = None) -> dict | None:
    if not alert_id:
        return None
    try:
        with _ALERT_LOCK:
            target = Path(path) if path is not None else Path(ALERTS_STATE)
            alerts = load_alerts(target)
            now = time.time()
            entry = None
            for existing in alerts:
                if existing.get("id") == alert_id:
                    entry = existing
                    break
            if entry is None:
                entry = {
                    "id": alert_id,
                    "severity": severity,
                    "message": message,
                    "ts": now,
                    "updated_at": now,
                    "count": 1,
                    "details": details or {},
                }
                alerts.append(entry)
            else:
                entry.update({
                    "severity": severity,
                    "message": message,
                    "updated_at": now,
                    "count": int(entry.get("count", 1) or 1) + 1,
                    "details": details or {},
                })
            atomic_write_json(target, _trim_alerts(alerts), indent=2)
            return dict(entry)
    except Exception as e:
        log.error("FAILED TO PERSIST ALERT %s: %s", alert_id, e)
        return None


def clear_alert(alert_id: str, path: Path | str | None = None) -> None:
    target = Path(path) if path is not None else Path(ALERTS_STATE)
    with _ALERT_LOCK:
        alerts = [a for a in load_alerts(target) if a.get("id") != alert_id]
        atomic_write_json(target, alerts, indent=2)
