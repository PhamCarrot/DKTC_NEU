# Kiến trúc hệ thống

Flask chạy trên máy người dùng tại `127.0.0.1` và phục vụ giao diện trong `ui/`. SQLite lưu kế hoạch, lớp đã đăng ký và lịch sử lệnh. Trình duyệt nhận cập nhật qua Server-Sent Events (SSE). Khi khởi động, app khóa thư mục dữ liệu để hai tiến trình không cùng ghi vào một hồ sơ.

## Cấu trúc mã nguồn

| Thành phần | Trách nhiệm chính |
| --- | --- |
| `app.py`, `supervise.py` | Điểm vào CLI, nạp cấu hình, tạo `Runtime`/Flask app và giám sát khởi động lại tiến trình |
| `neu/api.py` | Toàn bộ endpoint HTTP `/api/*`, luồng SSE `/api/events`, kiểm soát `Host`/`Origin` và token chống CSRF |
| `neu/engine/runtime.py`, `neu/engine/session.py` | Lớp `Runtime` tổng hợp vòng đời phiên, đăng nhập, quản lý vòng lặp nền, sức khỏe hệ thống và snapshot |
| `neu/engine/gate.py` | Vòng lặp `GateLoop` và `GateMixin`: thăm dò quota, đổi đợt/học kỳ và cơ chế phát hiện "mở giả" |
| `neu/engine/catalog.py` | `CatalogMixin`: kéo danh mục theo loại hình, đọc lớp ẩn theo `StudyUnitID` khi đồng bộ hoặc khi mở danh sách chuyển lớp cùng môn, cập nhật ghế và lớp đã đăng ký |
| `neu/engine/planner.py`, `neu/engine/settings.py` | `PlannerMixin`: quản lý kế hoạch chính/dự phòng, tính xung đột lịch, trần tín chỉ `18/25` và cài đặt |
| `neu/engine/execute.py`, `neu/engine/reconcile.py` | `WriteExecutor` ghi intent và gửi lệnh ghi. `Reconciler` kiểm kết quả từ dữ liệu đã đăng ký. `ReconcileMixin` xử lý kết quả, phục hồi intent và mở khóa thủ công |
| `neu/engine/actions.py` | `ActionsMixin`: xử lý thao tác tay (`precheck`, `register`, `drop`, `swap`) và kiểm tra điều kiện cấu trúc |
| `neu/engine/decide.py`, `neu/engine/swap.py`, `neu/engine/swap_reconcile.py`, `neu/mutations.py` | Bộ quyết định tự đăng ký, chuỗi đổi lớp cùng/khác môn, khóa ghi và sổ giữ chỗ nguyên tử `ReservationBook` |
| `neu/engine/watch.py`, `neu/engine/sync.py`, `neu/engine/budget.py` | Vòng canh ghế đa luồng, đồng bộ `GetAllClassRegisted` và bộ điều phối `RequestBudget` (giới hạn mặc định `10 req/s`, tối đa `6` kết nối song song) |
| `neu/adapter.py`, `neu/portal.py`, `neu/auth.py`, `neu/registrar.py` | Định nghĩa endpoint/trường dữ liệu NEU, `PortalClient` (allowlist + không theo redirect), đăng nhập JWT một luồng và tạo body lệnh ghi |
| `neu/semester.py`, `neu/schedule.py` | Máy trạng thái cổng đăng ký `GateTracker`, phân tích ca/tiết/tuần học từ `Schedules` và tính trùng lịch |
| `neu/store.py`, `neu/statefiles.py`, `neu/secrets.py` | Lưu trữ SQLite (kèm backup luân phiên), cảnh báo bền ngoài DB và lưu mật khẩu/token bằng Windows Credential Manager hoặc RAM |
| `neu/notify/browser.py`, `neu/notify/hub.py`, `neu/notify/errors.py`, `neu/discord.py` | Hàng đợi phát sự kiện `EventBus` cho trình duyệt và luồng gửi thông báo nền qua Telegram / Discord |

## Luồng xử lý một lệnh đăng ký

1. Người dùng bấm gửi qua `Runtime.register`, `drop` hoặc `swap`. Với mục Tự động, `Decider` chỉ được gửi khi công tắc Tự đăng ký đang bật.
2. `ReservationBook.try_reserve` kiểm môn, lịch học và tín chỉ cùng lúc. Hai lệnh đang chờ gửi cũng phải tính phần tín chỉ đã giữ cho nhau.
3. `WriteExecutor` lưu ý định gửi vào bảng `attempts` trước khi xin lượt mạng từ `RequestBudget`. Bản ghi có mã đợt, chương trình học và học kỳ.
4. Khi đến lượt gửi, `PortalClient.send` chạy lại `pre_send` để kiểm tra cổng và quyền gửi theo trạng thái mới nhất.
5. App chỉ ghi `verified` sau khi đọc `Rows` từ `GetAllClassRegisted` và thấy đúng kết quả trong đúng đợt, chương trình và học kỳ. Nếu hết thời gian chờ, gặp chuyển hướng `3xx` hoặc lỗi `5xx`, app giữ lệnh ở `unconfirmed` để đọc lại trước khi quyết định.

Khi mở một cơ sở dữ liệu cũ, một số lệnh có thể thiếu `program_id`. App giữ các lệnh này ở trạng thái Chưa xác nhận cho đến khi người dùng kiểm tra trên cổng NEU và chọn kết quả từng lệnh trong Nhật ký gửi.

Đường ghi giữ khóa theo mục và mã môn tới khi cập nhật trạng thái. Lần kiểm cuối của tự đổi lớp dùng dữ liệu đã đọc tại máy để tránh xin thêm vé mạng khi đang giữ vé ghi.

Danh sách đã đăng ký được đồng bộ theo đợt, chương trình và học kỳ. Vòng quota thử lại mốc mở cổng cho tới khi đọc
được Rows hợp lệ. Việc lấy lớp ẩn chạy trong luồng danh mục để đường đọc lại không chờ nó.

## Lưu trữ cục bộ trên máy

CSDL chính mặc định nằm tại `data/neu.db` (tự động duy trì 2 bản sao lưu luân phiên và kiểm tra tính toàn vẹn `quick_check` lúc khởi động). Log vận hành ghi ra `data/logs/app.log`. Các bí mật (mật khẩu cổng NEU, bot token Telegram, webhook Discord) mặc định cất trong Windows Credential Manager dưới tên dịch vụ `neu-monitor-v2` kèm mã băm của đường dẫn hồ sơ.

Các bảng SQLite chính gồm:
- `settings`: cài đặt người dùng, học kỳ đang chọn, lịch tín chỉ và cờ dừng cấu trúc.
- `sync_state`: dấu thời gian và trạng thái đồng bộ gần nhất của quota, danh mục và danh sách đã đăng ký.
- `courses`, `classes`: danh mục môn học và các lớp học phần đã phân tích sẵn lịch học.
- `plan_items`, `plan_options`: danh sách mục trong kế hoạch và các lựa chọn lớp kèm thứ hạng ưu tiên.
- `registered`: ảnh chụp lớp đã đăng ký gần nhất từ portal.
- `attempts`: nhật ký intent và đối soát, gồm `turn_id`, `program_id`, `old_class_id` khi chuyển nhóm và `swap_target_class_id` cho gốc của chuỗi đổi khác môn.
  Gốc chuỗi lưu thêm `rollback_credits` từ lớp đang giữ trước khi gửi hủy. CSDL cũ giữ nguyên nhật ký và nhận giá trị `NULL` cho các lệnh cũ.
- `seat_events`: lịch sử biến động số ghế trống của các lớp được theo dõi.
- `evidence`: dữ liệu chẩn đoán lúc chuyển trạng thái cổng và các câu từ chối (đã lọc bỏ thông tin định danh cá nhân).

## Giao diện (`ui/`)

`ui/js/notifications.js` xử lý Notification và Web Audio qua cài đặt trình duyệt. Âm phát sau tương tác cho phép của trình duyệt.

Khi đồng bộ, ảnh trạng thái chính và luồng sự kiện tiếp tục được áp dụng nếu đọc dữ liệu phụ lỗi. Chỉ phát lại sự kiện mới hơn thuộc đúng phiên của ảnh chụp.

Giao diện dùng ES modules trực tiếp. Mọi yêu cầu tới Flask đi qua `HttpApi` trong `ui/js/api.js`. `ui/js/app.js` cập nhật từng vùng khi nội dung thay đổi. `tickAges` cập nhật tuổi dữ liệu ghế tại chỗ để lần làm mới mỗi giây không ngắt kéo thả hoặc đóng menu đang mở. Nếu cảnh báo mới che nút đang được chọn bằng bàn phím, tiêu điểm chuyển sang nút mở rộng danh sách.

Đọc quota, danh mục và ghế gắn vào phiên, chương trình, học kỳ và thế hệ của bộ đệm. Khi chuyển ngữ cảnh, kết quả
đang bay bị bỏ; đổi chương trình xóa bộ đệm portal và giữ kế hoạch đã lưu. Đăng nhập thử dùng đối tượng xác thực riêng
để không làm mất phiên đang hoạt động.

## Khóa an toàn với cổng thật

- **Hủy và chuyển nhóm:** Kiểm soát bằng hai hằng số `REMOVE_TRANSFER_MANUAL_LOCKED_ON_REAL_PORTAL` (thao tác tay) và `REMOVE_TRANSFER_AUTO_LOCKED_ON_REAL_PORTAL` (tự động) trong `neu/adapter.py`, chỉ được mở qua thay đổi trực tiếp trong mã nguồn chứ không qua cấu hình runtime. Cả hai hằng số đều là `True` trong bản này.
- **Chế độ chỉ đọc (`--read-only`):** Vô hiệu hóa toàn bộ `WRITE_ENDPOINTS` ngay tại `PortalClient.check_allowed` trước khi chạm tới ngân sách request.
- **Tài khoản bị khóa / chặn IP:** Tự ngắt mạch khi nhận `403` liên tiếp hoặc sai thông tin đăng nhập `3` lần cho tới khi người dùng chủ động mở khóa.

Vé ngân sách giữ một suất cho request đang chuẩn bị. Suất đi vào cửa sổ trượt khi request được bàn giao cho HTTP transport và được trả ngay nếu kiểm tra gửi chặn request.
