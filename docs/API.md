# API của app

Giao diện gọi REST API ở `http://127.0.0.1:8788` và nghe SSE tại `GET /api/events`. Route nằm trong
`neu/api.py`, các hàm gọi tương ứng nằm trong `ui/js/api.js`.

## Gửi request

- `GET /` trả trang có token của lần chạy hiện tại trong thẻ meta `neu-mutation-token`.
- Gửi token trong header `X-NEU-Token` với `POST`, `PUT`, `PATCH`, `DELETE`. App chỉ nhận request từ loopback.
  Với `invalid_token`, giao diện lấy token mới và thử lại một lần.
- Lỗi trả JSON với `error`, `code` và `details`. Các mốc thời gian dùng Unix giây.

## Các route

| Việc | Route |
| --- | --- |
| Xem phiên và đăng nhập | `GET /api/session`, `POST /api/session`, `DELETE /api/session` |
| Mở lại đăng nhập, đổi chương trình | `POST /api/session/unlock`, `PUT /api/session/program` |
| Chọn kỳ | `GET /api/semesters`, `PUT /api/semester` |
| Tải trạng thái và mở SSE | `GET /api/state`, `GET /api/events` |
| Xem hoặc làm mới danh mục | `GET /api/classes`, `POST /api/classes/refresh` |
| Đọc và sửa kế hoạch | `GET /api/plan`, `POST /api/plan/items`, `PATCH /api/plan/items/<id>`, `DELETE /api/plan/items/<id>` |
| Đổi thứ tự hoặc chạy lại một mục | `POST /api/plan/order`, `POST /api/plan/items/<id>/resume` |
| Đồng bộ, thử lại hoặc xác nhận đổi đợt | `POST /api/registered/sync`, `POST /api/bot/retry`, `POST /api/gate/acknowledge` |
| Đọc và xử lý cảnh báo | `GET /api/alerts`, `DELETE /api/alerts/<id>` |
| Kiểm tra trước, đăng ký, hủy hoặc đổi lớp | `POST /api/actions/precheck`, `POST /api/actions/register`, `POST /api/actions/drop`, `POST /api/actions/swap` |
| Đọc nhật ký gửi | `GET /api/attempts` |
| Cài đặt và gửi tin thử | `GET /api/settings`, `PATCH /api/settings`, `POST /api/notify/test` |

`/api/state` trả kế hoạch, tín chỉ, danh sách đã đăng ký, cảnh báo và trạng thái cổng. Sau request đăng ký, đọc
`attempt.outcome` và `reason` để biết kết quả. Hai route hủy và đổi trả `403 capability_locked` với cổng NEU.
Khi sửa lớp và `mode` cùng request, lỗi `invalid_mode` có thể xảy ra sau khi lớp đã đổi.

## Cài đặt

| Key | Mặc định hoặc giới hạn |
| --- | --- |
| `auto_register_enabled`, `precheck_auto` | Tắt |
| `credit_cap` | 25, trong khoảng 1–60 |
| `max_req_per_sec` | 10, trong khoảng 1–10 |
| `gate_concurrency` | 3, trong khoảng 1–6 |
| `sound_enabled`, `browser_notify_enabled`, `telegram_enabled`, `discord_enabled` | Bật, Telegram/Discord cần cấu hình riêng |
| `telegram_chat_id` | `null` khi chưa cấu hình |
| `telegram_bot_token`, `discord_webhook_url` | Chỉ ghi. Gửi `null` để xóa |

## SSE và cảnh báo

SSE gửi `ping` khi kết nối rồi báo thay đổi qua `seat_batch`, `attempt`, `plan`, `gate`, `health`, `credits`,
`registered` và `alert`. Khi nhận `stream_gap`, giao diện tải lại `GET /api/state`. App có thể nối tiếp từ
`Last-Event-ID` nếu lịch sử event vẫn còn trong bộ đệm.

Các loại cảnh báo gồm `db_corrupt`, `circuit_open`, `auth_locked`, `turn_changed`, `semester_mismatch`,
`false_open` và `lost_seat`.

## Mã lỗi để tra log

| HTTP | Code |
| --- | --- |
| 400 | `invalid_setting`, `invalid_mode`, `invalid_program`, `invalid_order`, `invalid_limit`, `invalid_body`, `missing_fields`, `duplicate_class`, `confirm_required` |
| 401 | `not_authenticated`, `invalid_credentials` |
| 403 | `invalid_token`, `foreign_origin`, `foreign_host`, `capability_locked` |
| 404, 405 | `not_found`, `item_not_found`, `class_not_found`, `method_not_allowed` |
| 409 | `setup_incomplete`, `gate_open`, `gate_closed`, `item_locked`, `class_in_other_item`, `held_option_required`, `not_resumable`, `not_dismissible`, `not_registered`, `nothing_to_acknowledge`, `reconcile_pending`, `no_class_object` |
| 423 | `auth_locked` |
| 500, 502 | `internal_error`, `secret_store_failed`, `portal_unreachable`, `precheck_failed` |
| Khác | `http_error` |
