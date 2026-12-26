from __future__ import annotations

import logging
import re
import time
import unicodedata

log = logging.getLogger("neu.evidence")

MASK = "…"
MESSAGE_KEYS = ("message", "Message", "error", "msg")
MESSAGE_LIMIT = 300
INPUT_LIMIT = 2000
KEY_LIMIT = 40
DEPTH_LIMIT = 4
SAFE_KEY = re.compile(r"[A-Za-z_]{1,40}[0-9]{0,2}")
TOKEN = re.compile(r"[^\W_]+|\s+|.", re.DOTALL)
PUNCTUATION = frozenset(".,:;!?()-/#'\"%")

WORDS = frozenset(unicodedata.normalize("NFC", """
ai bạn bao bảng báo bắt bằng bận bị biểu buộc bù bởi các cách cải cao cấm cần cập cầu chỉ chính cho chọn chỗ chờ
chuyển chương chưa chế có còn cổng cùng cũng cũ của công cuối dạng danh dục dữ do dưới đã đang đào đại đầu đầy đây
đăng đến để đều điều định đó đóng đổi đối đơn đợi đủ được đợt đúng gian gì giáo giây giờ giới giữ gửi hạn hai hành
hãy hay hết hệ hiện hình hoạch hoàn học hoá hóa hoặc hơn hợp huỷ hủy ích ít kế kết khác khẩu khi khiển khoa khoá
khoản khóa khối không kiểm kiếm kiện kỳ ký là lại làm lần lập lệ lên lịch liên liệu loại lòng lỗi lớn lớp luật lượng
lý mã mật máy mỗi môn mới một mở mục năm nào nay này nên nếu nghỉ ngành ngày ngoài người nguyện nhanh nhận nhập nhất
nhật nhiêu nhiều nhóm nhỏ như những nợ nội nộp nữa ở phải phần phép phí phiên phòng phụ phút quá quản quyền quyết ra
rằng rồi sách sai sau sẽ sĩ sinh số song sự tại tác tài tải tạm tạo tất tên thao tham tháng thành thay theo thất thấy
thể thêm thi thiếu thiểu thì thời thống thông thu thuộc thử thức thực tiên tiền tiếp tiết tìm tin tín tính tối tồn
tổng tra trả trên trình trong trùng truy trước trường từ tự tục tuyến tuần tượng và vào vẫn về vì việc viên với vui
vượt vực vụ xác xảy xem xin xong xử ý yêu
access allowed bad denied error failed forbidden found gateway internal invalid many not request requests server
service success timeout too unauthorized unavailable
""").split())


def _capitalized(word: str) -> bool:
    return word != word.lower()


def _allowed(words: list[str], index: int, sentence_start: bool) -> bool:
    word = words[index]
    if word.isdigit():
        neighbours = words[max(index - 1, 0):index] + words[index + 1:index + 2]
        return len(word) <= 3 and not any(w.isdigit() for w in neighbours)
    if word.lower() not in WORDS:
        return False
    if not _capitalized(word):
        return True
    if not sentence_start or word != word.capitalize():
        return False
    following = words[index + 1] if index + 1 < len(words) else ""
    return following.isdigit() or not _capitalized(following)


def filter_message(text: str) -> str:
    text = unicodedata.normalize("NFC", str(text or ""))[:INPUT_LIMIT]
    tokens = TOKEN.findall(text)
    words = [t for t in tokens if t[0].isalnum()]
    out, index, sentence_start = [], 0, True
    for token in tokens:
        if token[0].isalnum():
            out.append(token if _allowed(words, index, sentence_start) else MASK)
            index += 1
            sentence_start = sentence_start and token.isdigit()
        elif token.isspace():
            out.append(" ")
        elif token in PUNCTUATION:
            out.append(token)
            sentence_start = sentence_start or token in ".!?"
        else:
            out.append(" ")
    joined = " ".join("".join(out).split())
    return re.sub(rf"{MASK}(?:[ .,/-]*{MASK})+", MASK, joined)[:MESSAGE_LIMIT]


def response_shape(value, depth: int = 0):
    if isinstance(value, dict):
        if depth >= DEPTH_LIMIT:
            return "object"
        return {(key if SAFE_KEY.fullmatch(str(key)) else "?"): response_shape(item, depth + 1)
                for key, item in list(value.items())[:KEY_LIMIT]}
    if isinstance(value, list):
        if depth >= DEPTH_LIMIT:
            return "list"
        return [response_shape(value[0], depth + 1)] if value else []
    if value is None:
        return "null"
    return type(value).__name__


def describe_reply(reply) -> tuple[object, str]:
    if reply is None:
        return None, ""
    if not reply.json_ok:
        return ("text" if reply.text else "empty"), filter_message(reply.text)
    data = reply.data
    message = data if isinstance(data, str) else ""
    if isinstance(data, dict):
        message = next((data[k] for k in MESSAGE_KEYS if isinstance(data.get(k), str) and data[k]), "")
    return response_shape(data), filter_message(message)


def record_write(store, attempt: dict, reply) -> None:
    try:
        latency = getattr(reply, "latency_ms", None)
        if reply is None and attempt.get("fired_at"):
            latency = int((time.time() - attempt["fired_at"]) * 1000)
        fields, message = describe_reply(reply)
        store.record_evidence("write", {
            "action": attempt["action"], "attempt_id": attempt["attempt_id"], "outcome": attempt["outcome"],
            "kind": attempt.get("kind"), "http_status": getattr(reply, "status", None), "latency_ms": latency,
            "fields": fields, "message": message,
        })
    except Exception as e:
        log.warning("không ghi được evidence của lệnh ghi: %s", type(e).__name__)


def record_settled(store, attempt: dict, outcome: str, via: str) -> None:
    try:
        store.record_evidence("write_settled", {"action": attempt["action"], "attempt_id": attempt["attempt_id"],
                                                "outcome": outcome, "via": via})
    except Exception as e:
        log.warning("không ghi được evidence của kết quả lệnh ghi: %s", type(e).__name__)
