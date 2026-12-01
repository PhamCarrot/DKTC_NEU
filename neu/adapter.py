from __future__ import annotations

import re
from urllib.parse import urlsplit


EP_LOGIN = "Authen/Authenticate"

EP_STUDY_PROGRAM_REGIST = "Authen/GetAllStudyProgramRegist"
EP_STUDY_TYPES = "Authen/GetAllStudyType"
EP_YEAR_TERM = "Schedule/GetAllYearStudyAndTerm"

EP_CATALOG = "Regist/GetAllClassAllowRegist"

EP_CLASSES = "Regist/GetAllScheduleUnitAllowRegist"

EP_REGISTED = "Regist/GetAllClassRegisted"

EP_QUOTA = "Regist/GetRegistSemesterCreditQuota"

EP_CHECK_EXITS = "Regist/CheckExitsRegist"
EP_CHECK_EXITS_CHANGE = "Regist/CheckExitsRegistChange"

EP_REGIST = "Regist/RegistScheduleStudyUnit"

EP_REMOVE = "Regist/RemoveScheduleStudyUnit"


P1 = "ReqParam1"
P2 = "ReqParam2"
P3 = "ReqParam3"
P4 = "ReqParam4"
P5 = "ReqParam5"


F_CLASS_ID = "CurriculumID"
F_CLASS_ID_ALT = "ScheduleStudyUnitAlias"
F_CLASS_NAME = "CurriculumName"
F_STUDY_UNIT = "StudyUnitID"
F_STUDY_UNIT_ALT = "StudyUnitId"
F_CREDITS = "Credits"
F_MAX_STUDENTS = "MaxStudentNumber"
F_NUM_STUDENTS = "NumberOfStudents"
F_SEATS_EMPTY = "NumberRegistOfEmpty"
F_SCHEDULES = "Schedules"
F_PROFESSOR = "ProfessorName"
F_NUM_CHILDS = "NumberOfChilds"
F_PARENT_ID = "ParentID"

F_GROUP_NAME = "CurriculumTypeGroupName"
F_SELECTION_NAME = "SelectionName"
F_SELECTION_ID = "SelectionID"
F_CURRICULUM_TYPE = "CurriculumType"
F_NUM_CLASSES = "NumberOfScheduleStudyUnit"

F_REGISTED_ROWS = "Rows"
F_REGISTED_CLASS_ID = "ScheduleStudyUnitID"
F_REGISTED_PARENT_ID = "ParentScheduleStudyUnitID"
F_ROW_DELETE = "IsDelete"
F_ROW_TRANSFER = "IsTranfer"

F_CHK_CONFLICT = "IsConflict"
F_CHK_FULL = "IsFull"
F_CHK_MESSAGE = "Message"

F_QUOTA_TURN_ID = "IdDot"
F_QUOTA_YEAR = "YearStudy"
F_QUOTA_TERM = "TermID"
F_QUOTA_BEGIN = "BeginDate"
F_QUOTA_END = "EndDate"


REGIST_TYPES: list[dict] = [
    {"code": "KH",   "name": "Kế hoạch",            "order": 0,  "map_id": "IsRegistPlan"},
    {"code": "NKH",  "name": "Ngoài kế hoạch",      "order": 1,  "map_id": "IsRegistOutPlan"},
    {"code": "LSV",  "name": "Theo lớp sinh viên",  "order": 3,  "map_id": "IsRegistClassStudent"},
    {"code": "HB",   "name": "Học bù",              "order": 4,  "map_id": "IsHocBu"},
    {"code": "GDTC", "name": "Giáo dục thể chất",   "order": 5,  "map_id": "IsGDTC"},
    {"code": "HL",   "name": "Học lại",             "order": 10, "map_id": "IsRegistSecond"},
    {"code": "CT",   "name": "Cải thiện",           "order": 15, "map_id": "IsRegistImprove"},
    {"code": "HV",   "name": "Học vượt",            "order": 20, "map_id": "IsRegistCross"},
    {"code": "NCT",  "name": "Ngoài chương trình",  "order": 25, "map_id": "IsRegistOutProgram"},
]

DEFAULT_REGIST_TYPE = "KH"
SEARCH_ONLY_TYPES = frozenset({"NCT"})
CATALOG_TYPES = [t for t in REGIST_TYPES if t["code"] not in SEARCH_ONLY_TYPES]


def class_id_of(cls: dict) -> str | None:
    if not isinstance(cls, dict):
        return None
    return cls.get(F_CLASS_ID) or cls.get(F_CLASS_ID_ALT)


def class_rows_valid(rows) -> bool:
    if not isinstance(rows, list):
        return False
    ids = [class_id_of(row) for row in rows]
    return all(isinstance(value, str) and value.strip() for value in ids)


def registered_rows_valid(rows) -> bool:
    return isinstance(rows, list) and all(
        isinstance(row, dict) and isinstance(row.get(F_REGISTED_CLASS_ID), str)
        and bool(row[F_REGISTED_CLASS_ID].strip()) for row in rows
    )


PORTAL_API_BASE = "https://tinchi-api.neu.edu.vn/api/"
REAL_PORTAL_HOSTS = frozenset({"tinchi-api.neu.edu.vn"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

STATIC_HEADERS = {
    "apikey": "pscRBF0zT2Mqo6vMw69YMOH43IrB2RtXBS0EHit2kzv",
    "clientid": "dtl",
    "Referer": "https://tinchi.neu.edu.vn/",
    "Origin": "https://tinchi.neu.edu.vn",
    "User-Agent": "Mozilla/5.0",
}

ACTION_REGIST = "REGIST"
ACTION_CHANGE = "CHANGE"

READ_ENDPOINTS = {
    EP_LOGIN: "POST",
    EP_STUDY_PROGRAM_REGIST: "GET",
    EP_STUDY_TYPES: "GET",
    EP_YEAR_TERM: "GET",
    EP_CATALOG: "POST",
    EP_CLASSES: "POST",
    EP_QUOTA: "GET",
    EP_REGISTED: "POST",
    EP_CHECK_EXITS: "POST",
    EP_CHECK_EXITS_CHANGE: "POST",
}
WRITE_ENDPOINTS = {EP_REGIST: "POST", EP_REMOVE: "POST"}
ALLOWED_ENDPOINTS = {**READ_ENDPOINTS, **WRITE_ENDPOINTS}

REMOVE_TRANSFER_MANUAL_LOCKED_ON_REAL_PORTAL = True
REMOVE_TRANSFER_AUTO_LOCKED_ON_REAL_PORTAL = True
DESTRUCTIVE_ENDPOINTS = frozenset({EP_REMOVE})
DESTRUCTIVE_MANUAL_LOCK_REASON = (
    "Hủy và chuyển lớp thao tác tay đang khóa cứng trong code cho tới khi được chủ dự án duyệt mở khóa."
)
DESTRUCTIVE_AUTO_LOCK_REASON = (
    "Hủy và chuyển lớp đường tự động đang khóa cứng trong code cho tới khi có ít nhất một lần hủy và một lần"
    " chuyển lớp thật thành công trong bảng evidence (thử khi cổng mở lại vào tháng 5 năm sau)."
)
DESTRUCTIVE_LOCK_REASON = DESTRUCTIVE_MANUAL_LOCK_REASON


def is_destructive_request(endpoint: str, params: dict | None = None) -> bool:
    if endpoint == EP_REMOVE:
        return True
    if endpoint == EP_REGIST and str((params or {}).get("Action") or "").upper() == ACTION_CHANGE:
        return True
    return False


def destructive_manual_locked_for(api_base: str) -> bool:
    host = (urlsplit(api_base).hostname or "").lower()
    return bool(REMOVE_TRANSFER_MANUAL_LOCKED_ON_REAL_PORTAL) and host not in LOOPBACK_HOSTS


def destructive_auto_locked_for(api_base: str) -> bool:
    host = (urlsplit(api_base).hostname or "").lower()
    return bool(REMOVE_TRANSFER_AUTO_LOCKED_ON_REAL_PORTAL) and host not in LOOPBACK_HOSTS


def destructive_locked_for(api_base: str, *, auto: bool = False) -> bool:
    return destructive_auto_locked_for(api_base) if auto else destructive_manual_locked_for(api_base)


def row_allows(row: dict | None, flag: str) -> bool:
    if not isinstance(row, dict) or flag not in row or row[flag] is None:
        return True
    return bool(row[flag])


def is_parent_or_child(raw: dict | None) -> bool:
    if not isinstance(raw, dict):
        return False
    childs = raw.get(F_NUM_CHILDS)
    try:
        if childs is not None and int(childs) > 0:
            return True
    except (TypeError, ValueError):
        pass
    for key in (F_PARENT_ID, F_REGISTED_PARENT_ID):
        if str(raw.get(key) or "").strip():
            return True
    return False


REJECT_OVER_CREDIT = ("so tin chi da vuot qua",)
REJECT_ALREADY = ("da dang ky mon hoc nay",)
REJECT_FULL = ("da du si so", "da du so luong", "het cho", "lop da day")
REJECT_CONFLICT = ("trung lich",)
HARD_FAILURE_MARKERS_200 = ("khong thanh cong", "that bai")
SOFT_FAILURE_MARKERS_200 = ("loi",)
SUCCESS_MARKERS_200 = ("thanh cong",)


def fold_text(text) -> str:
    import unicodedata
    s = unicodedata.normalize("NFD", str(text or "")).replace("đ", "d").replace("Đ", "D")
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return " ".join(s.lower().split())


def portal_message(payload, text: str = "") -> str:
    if isinstance(payload, dict):
        for key in ("message", "Message", "error", "msg"):
            if payload.get(key):
                return str(payload[key])
        return json_dumps_short(payload)
    if isinstance(payload, str):
        return payload
    return str(text or "")[:500]


def json_dumps_short(obj, limit: int = 500) -> str:
    import json
    try:
        return json.dumps(obj, ensure_ascii=False)[:limit]
    except (TypeError, ValueError):
        return str(obj)[:limit]


def classify_rejection(message: str) -> str:
    folded = fold_text(message)
    for kind, needles in (("over_credit", REJECT_OVER_CREDIT), ("already", REJECT_ALREADY),
                          ("full", REJECT_FULL), ("conflict", REJECT_CONFLICT)):
        if any(n in folded for n in needles):
            return kind
    return "unknown"


def _has_marker(folded: str, markers) -> bool:
    return any(re.search(r"\b" + re.escape(m) + r"\b", folded) for m in markers)


def success_body_says_failure(message: str) -> bool:
    folded = fold_text(message)
    if _has_marker(folded, HARD_FAILURE_MARKERS_200):
        return True
    if _has_marker(folded, SUCCESS_MARKERS_200):
        return False
    return _has_marker(folded, SOFT_FAILURE_MARKERS_200)


def flatten_catalog(data, regist_type: str = "KH") -> list[dict]:
    rtype = str(regist_type or DEFAULT_REGIST_TYPE).strip().upper() or DEFAULT_REGIST_TYPE
    out: list[dict] = []
    seen: set[str] = set()

    def add_course(sel: dict, group_name, selection_name) -> None:
        su = sel.get(F_STUDY_UNIT) or sel.get(F_STUDY_UNIT_ALT)
        if not su or su in seen:
            return
        seen.add(su)
        group = sel.get(F_GROUP_NAME) or group_name
        sel_group = sel.get(F_SELECTION_NAME) or selection_name
        group_path = f"{group} › {sel_group}" if group and sel_group and sel_group != group else (group or sel_group)
        out.append({
            "study_unit": su,
            "name": sel.get(F_CLASS_NAME),
            "credits": sel.get(F_CREDITS),
            "num_classes": sel.get(F_NUM_CLASSES),
            "group": group,
            "selection_group": sel_group,
            "selection_id": sel.get(F_SELECTION_ID),
            "curriculum_type": sel.get(F_CURRICULUM_TYPE),
            "group_path": group_path,
            "is_elective": bool(sel_group) or str(group or "").strip().lower() == "tự chọn",
            "regist_type": rtype,
        })

    def walk(node, group_name=None, selection_name=None) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item, group_name, selection_name)
            return
        if not isinstance(node, dict):
            return
        next_group = node.get(F_GROUP_NAME) or group_name
        next_selection = node.get(F_SELECTION_NAME) or selection_name
        if (node.get(F_STUDY_UNIT) or node.get(F_STUDY_UNIT_ALT)) and (node.get(F_CLASS_NAME) or node.get(F_CLASS_ID)):
            add_course(node, next_group, next_selection)
        for value in node.values():
            if isinstance(value, (list, dict)):
                walk(value, next_group, next_selection)

    walk(data if isinstance(data, list) else [data])
    return out


def seats_for(cls: dict) -> tuple[int | None, int | None, int | None]:
    def _i(v) -> int | None:
        if v is None or isinstance(v, bool):
            return None
        text = str(v).strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            try:
                num = float(text)
            except ValueError:
                return None
            return int(num) if num.is_integer() else None

    empty_key_present = F_SEATS_EMPTY in cls
    empty = _i(cls.get(F_SEATS_EMPTY)) if empty_key_present else None
    current = _i(cls.get(F_NUM_STUDENTS))
    maximum = _i(cls.get(F_MAX_STUDENTS))
    if empty is None and not empty_key_present and current is not None and maximum is not None:
        empty = max(0, maximum - current)
    return empty, current, maximum
