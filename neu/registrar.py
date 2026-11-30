from __future__ import annotations

import logging
import re

from neu import adapter

log = logging.getLogger("neu.registrar")


def normalize_regist_type(value: str | None, default: str = "KH") -> str:
    code = str(value or default).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{1,12}", code):
        raise ValueError(f"invalid regist_type: {value!r}")
    return code


class Registrar:

    def __init__(self, client, auth, api_base: str):
        self.client = client
        self.auth = auth
        self.api_base = api_base.rstrip("/") + "/"

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.auth.ensure_token(self.client)}"}

    def check_exits(self, class_objs: list[dict], study_program_id: str) -> dict:
        url = self.api_base + f"{adapter.EP_CHECK_EXITS}?StudyProgramID={study_program_id}"
        for attempt in range(2):
            resp = self.client.post(url, json=class_objs, headers=self._headers(), timeout=30)
            if resp.status_code == 401 and attempt == 0:
                self.auth.invalidate()
                continue
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError("unauthorized after re-login")


def write_request(action: str, class_objs: list[dict], *, turn_id: str, study_program_id: str,
                  regist_type: str) -> tuple[str, dict, list[dict]]:
    rtype = normalize_regist_type(regist_type)
    endpoint, act = {
        "regist": (adapter.EP_REGIST, adapter.ACTION_REGIST),
        "remove": (adapter.EP_REMOVE, adapter.ACTION_REMOVE),
        "transfer": (adapter.EP_TRANSFER, adapter.ACTION_TRANSFER),
    }[action]
    expected = 2 if action == "transfer" else 1
    if len(class_objs) != expected:
        raise ValueError(f"lệnh {action} cần {expected} đối tượng lớp")
    query = {"TurnID": str(turn_id), "Action": act, "StudyProgramID": str(study_program_id), "RegistType": rtype}
    return endpoint, query, list(class_objs)
