# Kiến trúc hệ thống

DKTC_NEU chạy như một tiến trình Python đơn trên máy người dùng (`127.0.0.1`), phục vụ giao diện web thuần HTML/CSS/ES modules trong `ui/` qua Flask, lưu trạng thái bền vững bằng SQLite và đẩy cập nhật thời gian thực tới trình duyệt qua Server-Sent Events (SSE). Mỗi thư mục dữ liệu chỉ cho phép một tiến trình chạy thông qua khóa mutex ở tầng khởi động.

## Cấu trúc mã nguồn

| Thành phần | Trách nhiệm chính |
| --- | --- |
| `app.py`, `supervise.py` | Điểm vào CLI, nạp cấu hình, tạo `Runtime`/Flask app và giám sát khởi động lại tiến trình |
| `neu/api.py` | Toàn bộ endpoint HTTP `/api/*`, luồng SSE `/api/events`, kiểm soát `Host`/`Origin` và token chống CSRF |
| `neu/engine/runtime.py` | Lớp `Runtime` tổng hợp vòng đời phiên, đăng nhập, quản lý vòng lặp nền, sức khỏe hệ thống và snapshot |
| `neu/engine/gate.py` | Vòng lặp `GateLoop` và `GateMixin`: thăm dò quota, đổi đợt/học kỳ và cơ chế phát hiện "mở giả" |
| `neu/engine/catalog.py` | `CatalogMixin`: kéo danh mục theo loại hình, đọc lớp ẩn theo `StudyUnitID`, cập nhật ghế và lớp đã đăng ký |
| `neu/engine/planner.py` | `PlannerMixin`: quản lý kế hoạch chính/dự phòng, tính xung đột lịch, trần tín chỉ `18/25` và cài đặt |
| `neu/engine/execute.py` | `WriteExecutor`, `Reconciler` và `ReconcileMixin`: ghi intent, gửi lệnh ghi, đối soát theo `turn_id` và phục hồi sau crash |
| `neu/engine/actions.py` | `ActionsMixin`: xử lý thao tác tay (`precheck`, `register`, `drop`, `swap`) và kiểm tra điều kiện cấu trúc |
| `neu/engine/decide.py`, `neu/engine/swap.py`, `neu/mutations.py` | Bộ quyết định tự đăng ký, chuỗi đổi lớp cùng/khác môn, khóa ghi và sổ giữ chỗ nguyên tử `ReservationBook` |
| `neu/engine/watch.py`, `neu/engine/sync.py`, `neu/engine/budget.py` | Vòng canh ghế đa luồng, đồng bộ `GetAllClassRegisted` và bộ điều phối `RequestBudget` (giới hạn mặc định `10 req/s`, tối đa `6` kết nối song song) |
| `neu/adapter.py`, `neu/portal.py`, `neu/auth.py`, `neu/registrar.py` | Định nghĩa endpoint/trường dữ liệu NEU, `PortalClient` (allowlist + không theo redirect), đăng nhập JWT một luồng và tạo body lệnh ghi |
| `neu/semester.py`, `neu/schedule.py` | Máy trạng thái cổng đăng ký `GateTracker`, phân tích ca/tiết/tuần học từ `Schedules` và tính trùng lịch |
| `neu/store.py`, `neu/statefiles.py`, `neu/secrets.py` | Lưu trữ SQLite (kèm backup luân phiên), cảnh báo bền ngoài DB và lưu mật khẩu/token bằng Windows Credential Manager hoặc RAM |
| `neu/notify/browser.py`, `neu/notify/hub.py`, `neu/notify/errors.py`, `neu/discord.py` | Hàng đợi phát sự kiện `EventBus` cho trình duyệt và luồng gửi thông báo nền qua Telegram / Discord |

## Luồng xử lý một lệnh đăng ký

1. **Sinh lệnh:** Lệnh ghi chỉ phát sinh từ hai nguồn hợp lệ là thao tác tay của người dùng (`Runtime.register`, `drop`, `swap`) hoặc bộ quyết định tự động (`Decider` khi công tắc chung đang bật).
2. **Giữ chỗ nguyên tử:** Trước khi ghi intent, `ReservationBook.try_reserve` kiểm tra đồng thời môn đang giữ, trùng lịch và trần tín chỉ dưới một khóa duy nhất để hai luồng chạy song song không vượt giới hạn.
3. **Ghi intent trước khi gửi:** `WriteExecutor` lưu bản ghi vào bảng `attempts` (kèm `turn_id` hiện tại) trước khi xin vé ngân sách `RequestBudget`.
4. **Kiểm quyền sát thời điểm gửi (`pre_send`):** Ngay sau khi lấy được vé từ `RequestBudget` và trước khi byte rời máy, `PortalClient.send` gọi lại `pre_send` để kiểm tra cổng, `turn_id` và trạng thái cho phép hiện hành.
5. **Xác nhận bằng readback:** Mã HTTP `200` chưa được tính là thành công. `WriteExecutor` chỉ chốt `verified` khi đọc lại `GetAllClassRegisted` (`Rows`) thấy kết quả khớp thao tác và khớp `turn_id`. Mọi phản hồi timeout, chuyển hướng `3xx` hoặc lỗi `5xx` đều chuyển sang `unconfirmed` để `Reconciler` theo dõi, tuyệt đối không tự gửi lại mù.

## Lưu trữ cục bộ trên máy

CSDL chính mặc định nằm tại `data/neu.db` (tự động duy trì 2 bản sao lưu luân phiên và kiểm tra tính toàn vẹn `quick_check` lúc khởi động). Log vận hành ghi ra `data/logs/app.log`. Các bí mật (mật khẩu cổng NEU, bot token Telegram, webhook Discord) mặc định cất trong Windows Credential Manager dưới tên dịch vụ `neu-monitor-v2`.

Các bảng SQLite chính gồm:
- `settings`: cài đặt người dùng, học kỳ đang chọn, lịch tín chỉ và cờ dừng cấu trúc.
- `sync_state`: dấu thời gian và trạng thái đồng bộ gần nhất của quota, danh mục và danh sách đã đăng ký.
- `courses`, `classes`: danh mục môn học và các lớp học phần đã phân tích sẵn lịch học.
- `plan_items`, `plan_options`: danh sách mục trong kế hoạch và các lựa chọn lớp kèm thứ hạng ưu tiên.
- `registered`: ảnh chụp lớp đã đăng ký gần nhất từ portal.
- `attempts`: nhật ký đầy đủ mọi lệnh ghi (intent, thời điểm gửi, mã trạng thái, kết quả đối soát, `turn_id`).
- `seat_events`: lịch sử biến động số ghế trống của các lớp được theo dõi.
- `evidence`: dữ liệu chẩn đoán lúc chuyển trạng thái cổng và các câu từ chối (đã lọc bỏ thông tin định danh cá nhân).

## Giao diện (`ui/`)

Giao diện sử dụng thuần ES modules, không qua bước đóng gói/build. Toàn bộ giao tiếp mạng với backend đi qua duy nhất lớp `HttpApi` trong `ui/js/api.js`. Vòng render ở `ui/js/app.js` cập nhật độc lập từng vùng DOM theo chuỗi HTML so sánh được; bộ đếm `tickAges` tự điền thời gian mẫu ghế trực tiếp để tránh dựng lại danh sách kế hoạch hàng giây gây đứt thao tác kéo thả hoặc đóng menu đang mở.

## Khóa an toàn với cổng thật

- **Hủy và chuyển nhóm:** Kiểm soát bằng hai hằng số `REMOVE_TRANSFER_MANUAL_LOCKED_ON_REAL_PORTAL` (thao tác tay) và `REMOVE_TRANSFER_AUTO_LOCKED_ON_REAL_PORTAL` (tự động) trong `neu/adapter.py`, chỉ được mở qua thay đổi trực tiếp trong mã nguồn chứ không qua cấu hình runtime. Hiện cả hai đang giữ `True` trên nhánh chính.
- **Chế độ chỉ đọc (`--read-only`):** Vô hiệu hóa toàn bộ `WRITE_ENDPOINTS` ngay tại `PortalClient.check_allowed` trước khi chạm tới ngân sách request.
- **Tài khoản bị khóa / chặn IP:** Tự ngắt mạch khi nhận `403` liên tiếp hoặc sai thông tin đăng nhập `3` lần cho tới khi người dùng chủ động mở khóa.
