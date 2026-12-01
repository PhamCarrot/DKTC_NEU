from __future__ import annotations

import re

from neu import adapter


def normalize_regist_type(value: str | None, default: str = "KH") -> str:
    code = str(value or default).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{1,12}", code):
        raise ValueError(f"invalid regist_type: {value!r}")
    return code


def write_request(action: str, class_objs: list[dict], *, turn_id: str, study_program_id: str,
                  regist_type: str) -> tuple[str, dict, list[dict] | dict]:
    if action == "remove":
        if len(class_objs) != 1 or not isinstance(class_objs[0], dict):
            raise ValueError("lệnh remove cần đúng một đối tượng lớp từ Rows")
        query = {"TurnID": str(turn_id), "StudyProgramID": str(study_program_id)}
        return adapter.EP_REMOVE, query, dict(class_objs[0])
    rtype = normalize_regist_type(regist_type)
    if len(class_objs) != 1:
        raise ValueError(f"lệnh {action} cần 1 đối tượng lớp")
    act = {"regist": adapter.ACTION_REGIST, "transfer": adapter.ACTION_CHANGE}[action]
    query = {"TurnID": str(turn_id), "Action": act, "StudyProgramID": str(study_program_id), "RegistType": rtype}
    return adapter.EP_REGIST, query, list(class_objs)
