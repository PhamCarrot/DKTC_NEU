# API cục bộ

App lắng nghe trên `http://127.0.0.1:8788` theo mặc định. Trình duyệt mở `GET /api/events` và đọc trạng thái qua `GET /api/state` khi kết nối hoặc kết nối lại. Mã xử lý API nằm trong `neu/api.py`, còn giao diện gọi API qua `ui/js/api.js`.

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

## Dữ liệu cho giao diện

### Trạng thái và sự kiện

- `GET /api/state` trả ảnh trạng thái gồm `server_time`, `last_event_id`, `session`, `semester`, `capabilities`, `gate`, `health`, `credits`, `registered_sync`, `settings`, `catalog_types`, `plan`, `plan_other_semesters`, `registered`, `alerts` và tối đa 20 lệnh trong `recent_attempts`.
- `health.quota_checked_at` là thời điểm đọc quota gần nhất. Giao diện lấy mốc này từ sự kiện `health` để hiện tuổi dữ liệu.

### Danh mục và kế hoạch

- `GET /api/classes` mặc định trả danh mục của học kỳ đang soạn. `course_id` lọc theo `StudyUnitID`. Thêm `include_hidden=1` hoặc `include_hidden=true` để lấy cả các lớp cùng môn bị ẩn khỏi danh mục. Mỗi mã lớp xuất hiện một lần. Lớp ẩn có thể có `regist_type: null`. Nếu thiếu dữ liệu trong bộ đệm, app có thể đọc thêm từ cổng. Lỗi đọc trả `502 portal_unreachable`.
- Mỗi học kỳ có tối đa 500 mục và mỗi mục có tối đa 50 lớp dự phòng. Khi sửa danh sách lớp cùng chế độ của mục, app kiểm tra cả hai trước khi lưu. Kích thước JSON yêu cầu tối đa 256 KiB.

### Sửa kế hoạch từ nhiều cửa sổ

- Khi thêm mục hoặc đổi chế độ hay danh sách lớp, giao diện gửi `expected_auto_register_enabled` bằng giá trị công tắc đã hiển thị. Nếu công tắc trên máy chủ vừa đổi, máy chủ từ chối toàn bộ thao tác với `409 stale_settings`. Tải lại trạng thái và kiểm tra trước khi thao tác lại.
- `PATCH /api/plan/items/<id>` nhận `append_backup` là một đối tượng gồm `class_id` và `regist_type`. Máy chủ nối vào danh sách mới nhất ngay trong khóa của mục. Không gửi cùng `primary` hoặc `backups`. Giới hạn vẫn là 50 dự phòng.
- Khi thay cả danh sách, giao diện gửi `expected_options` là mảng mã lớp theo thứ tự cũ, bắt đầu bằng lớp chính. Nếu thứ tự đã đổi, máy chủ trả `409 stale_options`. Các trường `expected_*` là tùy chọn để tương thích với máy khách cũ. Máy khách bỏ qua các trường này sẽ không được cảnh báo khi dữ liệu đã cũ.

### Tín chỉ

- `credits` có `used`, `cap`, `cap_source`, `schedule` và `planned_total`. Các giá trị `cap_source` gồm `default`, `schedule_round1`, `schedule_round2` và `registered_over_18`.
- `PUT /api/credit-schedule` lưu hai mốc theo phút cho học kỳ đang soạn. Trần mặc định là 18 tín chỉ. Trần tăng lên 25 khi tới `round2_at` hoặc tổng tín chỉ đã đăng ký vượt 18. App xét mở lại các mục từng dừng vì `over_credit`. Nếu kỳ chỉ có trần 25, đặt `round2_at` ngay sau `round1_at`.

## Gửi lệnh và đọc kết quả

### Quyền gửi

- `capabilities` có `read_only`, `register_enabled`, `drop_enabled`, `transfer_enabled`, `auto_upgrade_enabled` và `lock_reason`. Chạy với `--read-only` tắt mọi quyền gửi tới cổng. Giá trị `settings.auto_register_enabled` trong hồ sơ vẫn được giữ. Nếu giá trị này đang bật, giao diện hiện cảnh báo và cho phép tắt qua `PATCH /api/settings`. Đăng ký tay trả kết quả `blocked`. Khi khóa tay đang bật trên cổng NEU, `/api/actions/drop` và `/api/actions/swap` trả `403 capability_locked`.
- Mỗi lớp trong `registered` có `can_delete` và `can_transfer`, lấy từ `IsDelete` và `IsTranfer` trong `Rows`. App kiểm tra thêm `gate.allow`, `capabilities` và điều kiện của từng lớp.

### Kiểm tra trước khi gửi

- Các trường `regist_type` trong lệnh ghi nhận mã chữ và số dài tối đa 12 ký tự. Mã sai trả `400 invalid_body`.
- Giao diện chuyển `precheck_id` từ `POST /api/actions/precheck` sang `POST /api/actions/register`. Phiếu có hiệu lực một lần trong 30 giây. Phiếu mới cho cùng lớp và loại đăng ký thay thế phiếu cũ. Nếu phiếu hết hạn hoặc thông tin lớp, đợt, số tín chỉ hay xung đột thay đổi, kết quả là `attempt.outcome = blocked`. Bấm **Kiểm tra lại** để xem cảnh báo mới. Nếu không truyền mã phiếu, máy chủ tự tiền kiểm.
- `precheck.local_check.credit_unknown` báo thiếu số tín chỉ đã dùng hoặc số tín chỉ của lớp. App chặn lệnh vượt trần tín chỉ, kể cả khi đăng ký tay. Các lớp thuộc nhóm cha–con cũng bị chặn khi tiền kiểm, đăng ký tay và tự đăng ký. Lỗi `precheck_failed` chỉ báo lỗi đọc từ cổng hoặc lỗi mạng.
- `POST /api/actions/swap` nhận `acknowledge_warnings` để xác nhận cảnh báo lịch chưa đọc được hoặc xung đột khi chuyển nhóm cùng môn. App giữ chỗ cho lớp đích khi xử lý song song và dừng chuỗi khi đợt, chương trình hoặc học kỳ đổi. Chuyển nhóm chỉ được xác nhận khi danh sách đã đăng ký có lớp mới và đã bỏ lớp cũ.

### Khi một lệnh vẫn chưa rõ kết quả

`GET /api/attempts` lọc theo `outcome`, `action` và `item_id`. `limit` mặc định là 500 và nhận số nguyên từ 1 đến 2.000. Giá trị sai trả `400 invalid_limit`.

Sau khi kiểm tra danh sách lớp trên cổng NEU, người dùng có thể ghi nhận kết quả trên máy qua một trong hai API sau.

- `POST /api/plan/items/<id>/resolve-unconfirmed` nhận `{"resolution": "paused" | "waiting"}`. Trả `409 turn_still_active` nếu đợt gốc vẫn mở cho đúng chương trình và học kỳ. Trả `409 reconcile_pending` nếu mục cần người dùng xác nhận từng lệnh.
- `POST /api/attempts/<attempt_id>/resolve-unconfirmed` nhận `{"resolution": "applied" | "not_applied"}`. Trả `attempt` cùng `plan_item` nếu có. Trả `404 not_found` nếu không tìm thấy lệnh, `409 not_unconfirmed` nếu lệnh đã kết thúc, hoặc `409 turn_still_active` nếu vẫn đối soát tự động được trong đợt gốc. Sự kiện `attempt` của lần xác nhận này có `manually_resolved: true`.

Mục kế hoạch có `pending_unconfirmed_turns` cho các đợt thuộc chương trình và học kỳ đang xem, cùng `last_attempt.turn_id` cho lần gửi gần nhất. `can_resolve_unconfirmed` cho biết có thể mở khóa mục. Khi `requires_attempt_resolution` là `true`, giao diện hiện nút **Xem Nhật ký**. Nhật ký trả `program_id` và `can_resolve_unconfirmed` cho từng lệnh. Cảnh báo có `attempt_id` để người dùng chọn đúng lệnh.

## Tham số cài đặt (`/api/settings`)

`PATCH /api/settings` trả `400 invalid_setting` nếu khóa không có trong bảng.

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

- **Sự kiện SSE (`/api/events`):** Phát `ping` lúc kết nối và định kỳ giữ kết nối; đẩy các thay đổi trạng thái qua `seat_batch`, `attempt`, `plan`, `gate`, `health`, `credits`, `registered`, `session`, `catalog`, `settings` và `alert`. Sau mỗi lần lưu, `settings` mang cùng nội dung công khai như `GET /api/settings`, không kèm bí mật. `session` báo khi đăng nhập nền kết thúc. `catalog` báo danh mục vừa cập nhật để UI đọc danh sách lớp. Khung `ping` không có `id`. Header `Last-Event-ID` hoặc tham số `last_event_id` cho phép phát lại sự kiện. Khi đã mất dữ liệu, `stream_gap` mang con trỏ hiện hành để trình duyệt nối lại đúng phiên. Giao diện đọc lại `GET /api/state` và giữ sự kiện mới trong lúc đồng bộ.
- Khi trạng thái hoặc đợt của cổng đổi, server gửi thêm `plan` nếu kế hoạch đang xem có mục chưa xác nhận. Hàng kế hoạch và cảnh báo gắn với mục cập nhật nút mở khóa ngay khi nhận `gate`.
- **Các loại cảnh báo (`alert.kind`):** `db_corrupt`, `circuit_open`, `auth_locked`, `turn_changed`, `semester_mismatch`, `false_open`, `lost_seat`, `unconfirmed_turn_mismatch`.

## Bảng mã lỗi HTTP

| HTTP | Giá trị `code` |
| --- | --- |
| 400 | `invalid_setting`, `invalid_credit_schedule`, `invalid_mode`, `invalid_program`, `invalid_order`, `invalid_limit`, `invalid_body`, `missing_fields`, `duplicate_class`, `confirm_required` |
| 401 | `not_authenticated`, `invalid_credentials` |
| 403 | `invalid_token`, `foreign_origin`, `foreign_host`, `capability_locked` |
| 404, 405 | `not_found`, `item_not_found`, `class_not_found`, `method_not_allowed` |
| 409 | `setup_incomplete`, `gate_open`, `gate_closed`, `item_locked`, `class_in_other_item`, `held_option_required`, `not_resumable`, `not_unconfirmed`, `turn_still_active`, `not_dismissible`, `not_registered`, `nothing_to_acknowledge`, `reconcile_pending`, `no_class_object`, `stale_settings`, `stale_options` |
| 413 | `payload_too_large` |
| 423 | `auth_locked` |
| 500, 502 | `internal_error`, `secret_store_failed`, `portal_unreachable`, `precheck_failed` |
| Khác | `http_error` |
