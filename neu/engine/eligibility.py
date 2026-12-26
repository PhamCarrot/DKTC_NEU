from __future__ import annotations

from neu import adapter, schedule


def class_details(row: dict) -> tuple:
    return (row.get("course_id"), row.get("schedule_raw"), bool(row.get("parse_ok")),
            row.get("professor"), adapter.is_parent_or_child(row.get("raw")))


def registration_conflicts(cls: dict, registered: list[dict], held: str | None = None) -> list[str]:
    conflicts = []
    for row in registered:
        cid = row["class_id"]
        if cid in (cls["class_id"], held):
            continue
        if row.get("course_id") and row["course_id"] == cls["course_id"]:
            conflicts.append(f"Đã đăng ký môn {cls['course_id']} ở lớp {cid}.")
            continue
        state = schedule.conflict_state(cls, row)
        if state == "unknown" and cls.get("parse_ok"):
            conflicts.append(f"Không kiểm được trùng với lớp đã ĐK có lịch lỗi ({cid}).")
        elif state == "conflict":
            weeks = schedule.overlap_weeks(cls["slots"], row["slots"])
            name = (row.get("raw") or {}).get(adapter.F_CLASS_NAME) or cid
            conflicts.append(f"{cls['class_id']} trùng lịch với {name} ({cid}) · {schedule.format_weeks(weeks)}")
    return conflicts


def confirmation_details(cls: dict, local: dict, turn_id: str | None) -> tuple:
    return (turn_id, class_details(cls), local["credits"], tuple(sorted(local["conflicts"])))
