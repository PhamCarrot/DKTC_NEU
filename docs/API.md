# API cục bộ

App lắng nghe trên `http://127.0.0.1:8788` theo mặc định. Trình duyệt đọc trạng thái qua `GET /api/state` rồi nhận thay đổi qua `GET /api/events`. Mã xử lý API nằm trong `neu/api.py`, còn giao diện gọi API qua `ui/js/api.js`.

## Bảo mật và quy ước giao tiếp

- **Chỉ nhận kết nối cục bộ:** Mọi request cần `Host` là `127.0.0.1` hoặc `localhost`. Với request thay đổi trạng thái, server kiểm tra `Origin` và `Referer` nếu client gửi. Mỗi URL phải dùng HTTP(S), trỏ tới một trong hai host trên, có cùng cổng với server và không chứa thông tin đăng nhập.
- **Chống CSRF:** Khi tải `GET /`, HTML nhúng token của phiên chạy hiện tại vào `<meta name="neu-mutation-token">`. Mọi request ghi (`POST`, `PUT`, `PATCH`, `DELETE`) bắt buộc gửi kèm header `X-NEU-Token` khớp token này. Khi gặp lỗi `invalid_token` (ví dụ sau khi backend khởi động lại), client đọc lại trang chủ để làm mới token và thử lại một lần.
- **Định dạng dữ liệu:** Mọi payload dùng JSON UTF-8; các mốc thời gian hệ thống tính theo Unix timestamp (giây); riêng lịch tín chỉ dùng chuỗi giờ Việt Nam (`UTC+7`, `YYYY-MM-DDTHH:MM`). Mọi lỗi trả về dạng `{"error": "<mô tả>", "code": "<mã lỗi>", "details": {...}}`.

## Danh sách Endpoint

| Nhóm chức năng | Method & Path |
| --- | --- |
| Phiên đăng nhập | `GET /api/session`, `POST /api/session`, `DELETE /api/session` |
| Mở khóa đăng nhập / Đổi chương trình | `POST /api/session/unlock`, `PUT /api/session/program` |
| Học kỳ đang soạn | `GET /api/semesters`, `PUT /api/semester` |
| Toàn bộ trạng thái & luồng SSE | `GET /api/state`, `GET /api/events` |
| Danh mục lớp học phần | `GET /api/classes`, `POST /api/classes/refresh` |
| Kế hoạch đăng ký | `GET /api/plan`, `POST /api/plan/items`, `PATCH /api/plan/items/<id>`, `DELETE /api/plan/items/<id>` |
| Thứ tự, chạy lại & mở khóa đối soát | `POST /api/plan/order`, `POST /api/plan/items/<id>/resume`, `POST /api/plan/items/<id>/resolve-unconfirmed` |
| Đồng bộ & vận hành bot | `POST /api/registered/sync`, `POST /api/bot/retry`, `POST /api/gate/acknowledge` |
| Cảnh báo hệ thống | `GET /api/alerts`, `DELETE /api/alerts/<id>` |
| Thao tác đăng ký thủ công | `POST /api/actions/precheck`, `POST /api/actions/register`, `POST /api/actions/drop`, `POST /api/actions/swap` |
| Nhật ký lệnh ghi | `GET /api/attempts`, `POST /api/attempts/<attempt_id>/resolve-unconfirmed` |
| Cài đặt, lịch tín chỉ & thử thông báo | `GET /api/settings`, `PATCH /api/settings`, `PUT /api/credit-schedule`, `DELETE /api/credit-schedule`, `POST /api/notify/test` |

### Ghi chú hành vi quan trọng

- `GET /api/state` trả snapshot gồm `server_time`, `last_event_id`, `session`, `semester`, `capabilities`, `gate`, `health`, `credits`, `registered_sync`, `settings`, `catalog_types`, `plan`, `plan_other_semesters`, `registered`, `alerts` và tối đa 20 lần thử trong `recent_attempts`.
- `GET /api/attempts` nhận bộ lọc `outcome`, `action` và `item_id`. `limit` mặc định là 500. Server giới hạn giá trị trong khoảng 1–2.000 và trả `400 invalid_limit` nếu không phải số nguyên.
- `capabilities`: Gồm `read_only`, `register_enabled`, `drop_enabled`, `transfer_enabled`, `auto_upgrade_enabled` và `lock_reason`. `read_only` phản ánh cờ khởi động `--read-only`. Khi bật, mọi quyền ghi bị tắt và đăng ký tay trả lần thử `blocked`. Trên cổng NEU khi khóa tay trong code đang bật, `/api/actions/drop` và `/api/actions/swap` trả `403 capability_locked`.
- Đổi lớp giữ chỗ đích cùng các lệnh đang bay và dừng chuỗi khi đợt, chương trình hoặc học kỳ đổi. Kết quả chuyển nhóm chờ lớp mới xuất hiện và lớp cũ biến mất.
- `credits`: Gồm `used`, `cap` (`18` hoặc `25`), `cap_source` (`default`, `schedule_round1`, `schedule_round2`, `registered_over_18`), `schedule` và `planned_total`. `PUT /api/credit-schedule` lưu lịch cho học kỳ đang soạn. Trần mặc định là 18, tăng lên 25 khi đến `round2_at` hoặc khi danh sách đã đăng ký cho thấy tổng số tín chỉ vượt 18. Khi trần tăng, engine xét mở lại các mục từng bị dừng do `over_credit`. Với học kỳ chỉ có một mức 25, đặt `round2_at` ngay sau `round1_at`.
- Hai mốc lịch tín chỉ được lưu theo phút. Khi tiền kiểm báo vượt trần, app chặn đăng ký tay và không mở đường xác nhận bỏ qua.
- Lớp đặc biệt: Các lớp thuộc môn đã bị ẩn khỏi danh mục có thể có `regist_type: null` trong `registered`; mọi lớp có lớp con thực hành/bài tập (`NumberOfChilds > 0` hoặc `ParentID`) bị chặn ở cả `precheck`, đăng ký tay lẫn tự đăng ký. Lỗi `precheck_failed` chỉ báo trạng thái lỗi máy chủ/mạng, không lộ đường dẫn nội bộ của portal.
- Mỗi lớp trong `registered` có `can_delete` và `can_transfer`, lấy từ `IsDelete` và `IsTranfer` của dòng `Rows`. Quyền thực hiện còn cần cờ tương ứng trong `gate.allow`, quyền ghi trong `capabilities` và các điều kiện an toàn của lớp.
- `GET /api/classes`: Mặc định trả danh mục đang soạn. `course_id` lọc theo mã `StudyUnitID`. Kết hợp `course_id` với `include_hidden=1` hoặc `include_hidden=true` để lấy lớp cùng môn, gồm các lớp có `regist_type: null`, mỗi mã lớp một lần. Với môn đã đăng ký mà bộ đệm thiếu lớp thay thế, app có thể đọc thêm lớp theo mã môn từ cổng. Lỗi đọc trả `502 portal_unreachable`.
- `POST /api/actions/swap` dùng `acknowledge_warnings` cho chuyển nhóm cùng môn khi lịch chưa đọc được hoặc có xung đột. Sự kiện `attempt` do người dùng xác nhận kết quả có `manually_resolved: true`.
- Các trường `regist_type` trong thao tác ghi nhận mã chữ và số, tối đa 12 ký tự. Mã sai cú pháp trả `400 invalid_body`. `precheck.local_check.credit_unknown` báo thiếu số tín chỉ đã dùng hoặc số tín chỉ của lớp.
- Yêu cầu JSON tối đa 256 KiB. Mỗi học kỳ nhận tối đa 500 mục, mỗi mục tối đa 50 dự phòng. Khi đổi lựa chọn cùng chế độ, server kiểm kiểu dữ liệu và chế độ trước khi ghi lựa chọn.
- `health.quota_checked_at` được cập nhật trong sự kiện sức khỏe để hiện tuổi dữ liệu quota.

### Khi một lệnh vẫn chưa rõ kết quả

Người dùng kiểm tra danh sách lớp trên cổng NEU trước. Hai API dưới đây ghi nhận kết quả trên máy.

- `POST /api/plan/items/<id>/resolve-unconfirmed` nhận `{"resolution": "paused" | "waiting"}`. API trả `409 turn_still_active` nếu đợt gốc vẫn mở cho đúng chương trình và học kỳ. Nếu mục có lệnh cũ thiếu mã chương trình, API trả `409 reconcile_pending` để người dùng chuyển sang xác nhận từng lệnh.
- `POST /api/attempts/<attempt_id>/resolve-unconfirmed` nhận `{"resolution": "applied" | "not_applied"}` và trả `attempt` cùng `plan_item` nếu có. API trả `404 not_found` nếu thiếu lệnh, `409 not_unconfirmed` nếu lệnh đã kết thúc, hoặc `409 turn_still_active` nếu vẫn có thể đối soát tự động trong đợt gốc. Lệnh cũ thiếu mã chương trình dùng được cách này kể cả khi cổng đang mở.
- `pending_unconfirmed_turns` liệt kê các đợt có lệnh chờ thuộc chương trình và học kỳ đang xem. `can_resolve_unconfirmed` cho biết có thể mở khóa mục. Nếu `requires_attempt_resolution` là `true`, giao diện dẫn sang Nhật ký gửi. Nhật ký có `program_id` và `can_resolve_unconfirmed` cho từng lệnh. Cảnh báo có `attempt_id` để người dùng xác nhận đúng lệnh.

## Tham số cài đặt (`/api/settings`)

Cài đặt `credit_cap` chỉnh tay đã bị loại bỏ (`PATCH /api/settings` với khóa lạ trả `400 invalid_setting`).

| Khóa cài đặt | Kiểu / Mặc định / Giới hạn |
| --- | --- |
| `auto_register_enabled` | Boolean, mặc định `false` |
| `precheck_auto` | Boolean, mặc định `false` (hỏi `CheckExitsRegist` xem lớp còn chỗ trước khi tự gửi) |
| `max_req_per_sec` | Số nguyên, mặc định `10`, cho phép `1–10` |
| `gate_concurrency` | Số nguyên, mặc định `3`, cho phép `1–6` |
| `sound_enabled` | Boolean, mặc định `true` |
| `browser_notify_enabled` | Boolean, mặc định `true` |
| `telegram_enabled` | Boolean, mặc định `true` (chỉ gửi khi đã lưu token & chat ID) |
| `telegram_chat_id` | Chuỗi số hoặc `null` |
| `discord_enabled` | Boolean, mặc định `true` (chỉ gửi khi đã lưu webhook) |
| `telegram_bot_token`, `discord_webhook_url` | Chỉ ghi, được lưu theo hồ sơ. Token Telegram dùng dạng số:token. Webhook cần HTTPS và host ngoài máy cục bộ, ngoài portal. Gửi `null` để xóa. |

## Sự kiện SSE và Cảnh báo bền

- **Sự kiện SSE (`/api/events`):** Phát `ping` lúc kết nối và định kỳ giữ kết nối; đẩy các thay đổi trạng thái qua `seat_batch`, `attempt`, `plan`, `gate`, `health`, `credits`, `registered`, `session`, `catalog` và `alert`. `session` báo khi đăng nhập nền kết thúc. `catalog` báo danh mục vừa cập nhật để UI đọc danh sách lớp. Khung `ping` không có `id`. Header `Last-Event-ID` hoặc tham số `last_event_id` cho phép phát lại sự kiện. Khi đã mất dữ liệu, `stream_gap` mang con trỏ hiện hành để trình duyệt nối lại đúng phiên. Giao diện đọc lại `GET /api/state` và giữ sự kiện mới trong lúc đồng bộ.
- Khi trạng thái hoặc đợt của cổng đổi, server gửi thêm `plan` nếu kế hoạch đang xem có mục chưa xác nhận. Hàng kế hoạch và cảnh báo gắn với mục cập nhật nút mở khóa ngay khi nhận `gate`.
- **Các loại cảnh báo (`alert.kind`):** `db_corrupt`, `circuit_open`, `auth_locked`, `turn_changed`, `semester_mismatch`, `false_open`, `lost_seat`, `unconfirmed_turn_mismatch`.

## Bảng mã lỗi HTTP

| HTTP | Giá trị `code` |
| --- | --- |
| 400 | `invalid_setting`, `invalid_credit_schedule`, `invalid_mode`, `invalid_program`, `invalid_order`, `invalid_limit`, `invalid_body`, `missing_fields`, `duplicate_class`, `confirm_required` |
| 401 | `not_authenticated`, `invalid_credentials` |
| 403 | `invalid_token`, `foreign_origin`, `foreign_host`, `capability_locked` |
| 404, 405 | `not_found`, `item_not_found`, `class_not_found`, `method_not_allowed` |
| 409 | `setup_incomplete`, `gate_open`, `gate_closed`, `item_locked`, `class_in_other_item`, `held_option_required`, `not_resumable`, `not_unconfirmed`, `turn_still_active`, `not_dismissible`, `not_registered`, `nothing_to_acknowledge`, `reconcile_pending`, `no_class_object` |
| 413 | `payload_too_large` |
| 423 | `auth_locked` |
| 500, 502 | `internal_error`, `secret_store_failed`, `portal_unreachable`, `precheck_failed` |
| Khác | `http_error` |
