# Kiến trúc hệ thống

Flask chạy trên máy người dùng tại `127.0.0.1` và phục vụ giao diện trong `ui/`. SQLite lưu kế hoạch, lớp đã đăng ký và lịch sử lệnh. Trình duyệt nhận cập nhật qua Server-Sent Events (SSE). Trên Windows, app khóa thư mục dữ liệu để hai tiến trình không cùng ghi vào một hồ sơ.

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
| `neu/engine/eligibility.py` | Dùng chung quy tắc xung đột và nhận diện thay đổi thông tin lớp giữa bước chọn, tiền kiểm và gửi |
| `neu/engine/actions.py` | `ActionsMixin`: xử lý thao tác tay (`precheck`, `register`, `drop`, `swap`) và kiểm tra điều kiện cấu trúc |
| `neu/engine/decide.py`, `neu/engine/swap.py`, `neu/engine/swap_reconcile.py`, `neu/mutations.py` | Bộ quyết định tự đăng ký, chuỗi đổi lớp cùng/khác môn, khóa ghi và sổ giữ chỗ nguyên tử `ReservationBook` |
| `neu/engine/watch.py`, `neu/engine/sync.py`, `neu/engine/budget.py` | Vòng canh ghế đa luồng, đồng bộ `GetAllClassRegisted` và bộ điều phối `RequestBudget` (giới hạn mặc định `10 req/s`, tối đa `6` kết nối song song) |
| `neu/adapter.py`, `neu/portal.py`, `neu/auth.py`, `neu/registrar.py` | Định nghĩa endpoint/trường dữ liệu NEU, `PortalClient` (allowlist + không theo redirect), đăng nhập JWT một luồng và tạo body lệnh ghi |
| `neu/semester.py`, `neu/schedule.py` | Máy trạng thái cổng đăng ký `GateTracker`, phân tích ca/tiết/tuần học từ `Schedules` và tính trùng lịch |
| `neu/evidence.py` | Lọc phản hồi của lệnh ghi theo danh sách cho phép và ghi bản ghi `write`, `write_settled` vào bảng `evidence` |
| `neu/store.py`, `neu/statefiles.py`, `neu/secrets.py` | Lưu trữ SQLite (kèm backup luân phiên), cảnh báo bền ngoài DB và lưu mật khẩu/token bằng Windows Credential Manager hoặc RAM |
| `neu/notify/browser.py`, `neu/notify/hub.py`, `neu/notify/errors.py`, `neu/discord.py` | Hàng đợi phát sự kiện `EventBus` cho trình duyệt và luồng gửi thông báo nền qua Telegram / Discord |

## Đọc dữ liệu từ cổng

App đọc quota để biết cổng có cho đăng ký ở học kỳ đang soạn hay không. Khi cổng mở, vòng quota yêu cầu đọc danh sách đã đăng ký cho đến khi nhận được `Rows` hợp lệ, sau đó đọc lại định kỳ. Việc đọc này chạy ở luồng riêng, mỗi lúc một lượt, nên phản hồi chậm không làm trễ nhịp quota. Nếu cổng đóng rồi mở lại trong lúc đọc, app đọc lại trước khi cho tự gửi. Danh mục và số ghế cập nhật ở luồng riêng. Khi cổng mở sau trạng thái đóng hoặc chưa cho đăng ký, app yêu cầu tải lại danh mục nếu chưa có lớp. Việc lấy thêm lớp ẩn chạy trong luồng danh mục để bước đọc lại kết quả không phải chờ.

App gắn mỗi lần đọc vào phiên đăng nhập, chương trình, học kỳ và phiên bản bộ đệm hiện hành. Khi đổi chương trình, app xóa dữ liệu đã đọc từ cổng và giữ kế hoạch đã lưu. Phản hồi về muộn từ phiên hay chương trình cũ bị bỏ. App dùng đối tượng xác thực riêng khi thử đăng nhập để giữ phiên đang hoạt động.

## Luồng xử lý một lệnh đăng ký

Vòng canh ghi lại lịch, giảng viên và quan hệ cha–con ngay cả khi số ghế giữ nguyên. Khi hai lượt đọc chồng nhau, thời điểm bắt đầu đọc giúp giữ mẫu mới hơn. Kế hoạch và danh mục được phát lại khi dữ liệu lớp thay đổi.

Khi sửa mục, máy chủ so công tắc và thứ tự lớp mà trình duyệt đã thấy với trạng thái hiện hành. Cờ chế độ, các lựa chọn và hạng lớp đang giữ cùng nằm trong một giao dịch SQLite. Hai lần thêm dự phòng liên tiếp đều dựa trên danh sách mới nhất.

1. Người dùng bấm gửi qua `Runtime.register`, `drop` hoặc `swap`. Với mục Tự động, `Decider` chỉ được gửi khi công tắc Tự đăng ký đang bật.
2. `ReservationBook.try_reserve` kiểm môn, lịch học và tín chỉ cùng lúc. Các lệnh đang chờ cũng phải tính số tín chỉ đã giữ cho nhau.
3. `WriteExecutor` lưu ý định gửi, mã đợt, chương trình học và học kỳ vào bảng `attempts` trước khi xin lượt mạng.
4. `RequestBudget` giữ một suất ngay khi request chuẩn bị gửi. Khi chuyển request cho lớp HTTP, app tính suất đó vào cửa sổ giới hạn. `pre_send` kiểm lại quyền gửi, kể cả cờ của loại đăng ký tương ứng, và trạng thái cổng. Nếu bước này chặn lệnh, app trả suất đã giữ.
5. App ghi `verified` khi `GetAllClassRegisted` trả `Rows` đúng đợt, chương trình và học kỳ, đồng thời danh sách xác nhận đúng kết quả của lệnh. Hết thời gian chờ, chuyển hướng `3xx` và lỗi `5xx` đưa lệnh vào `unconfirmed` để đọc lại.

App giữ khóa theo mục và mã môn tới khi cập nhật kết quả. Lần kiểm tra cuối khi tự đổi lớp dùng dữ liệu app đã đọc, để bước đang giữ suất gửi không cần xin thêm suất mạng.

## Lưu trữ cục bộ trên máy

CSDL chính mặc định nằm tại `data/neu.db` (tự động duy trì 2 bản sao lưu luân phiên và kiểm tra tính toàn vẹn `quick_check` lúc khởi động). Log vận hành ghi ra `data/logs/app.log`. Các bí mật (mật khẩu cổng NEU, bot token Telegram, webhook Discord) mặc định cất trong Windows Credential Manager dưới tên dịch vụ `neu-monitor-v2` kèm mã băm của đường dẫn hồ sơ.

Các bảng SQLite chính gồm:
- `settings`: cài đặt người dùng, học kỳ đang chọn, lịch tín chỉ và cờ dừng cấu trúc.
- `sync_state`: dấu thời gian và trạng thái đồng bộ gần nhất của quota, danh mục và danh sách đã đăng ký.
- `courses`, `classes`: danh mục môn học và các lớp học phần đã phân tích sẵn lịch học.
- `plan_items`, `plan_options`: danh sách mục trong kế hoạch và các lựa chọn lớp kèm thứ hạng ưu tiên.
- `registered`: ảnh chụp lớp đã đăng ký gần nhất từ portal.
- `attempts`: nhật ký intent và đối soát, gồm `turn_id`, `program_id`, `old_class_id` khi chuyển nhóm và `swap_target_class_id` cho gốc của chuỗi đổi khác môn.
  Gốc chuỗi lưu thêm `rollback_credits` từ lớp đang giữ trước khi gửi hủy.
- `seat_events`: lịch sử biến động số ghế trống của các lớp được theo dõi.
- `evidence`: dữ liệu chẩn đoán lúc chuyển trạng thái cổng, các câu từ chối đã chuẩn hóa và bản ghi đã lọc của từng lệnh ghi (xem [bằng chứng lệnh ghi](PORTAL.md#bằng-chứng-lệnh-ghi)).

### Hồ sơ từ bản cũ

Khi nâng cấp SQLite, app giữ nguyên nhật ký đã có. Nếu lệnh thiếu `program_id`, người dùng kiểm tra trên cổng NEU rồi chọn kết quả của từng lệnh trong Nhật ký gửi. App không suy ra kết quả bằng danh sách lớp của chương trình đang chọn.

## Giao diện (`ui/`)

Giao diện gọi Flask qua `HttpApi` trong `ui/js/api.js`. `ui/js/sync.js` mở SSE, đọc trạng thái khi kết nối và phát lại sự kiện mới hơn con trỏ của ảnh trạng thái. Các cửa sổ nhận cùng sự kiện `settings`. Nếu một nguồn phụ lỗi, giao diện vẫn có thể áp dụng trạng thái chính và sự kiện hợp lệ đến sau.

`ui/js/app.js` cập nhật từng vùng giao diện khi nội dung đổi. `ui/js/render-timetable.js` tách các cột lớp theo ngày để khi rê chuột, lưới giờ học và ô chọn tuần vẫn giữ nguyên. Khi gõ trong danh mục lớn, `catalogResults` và `pickerResults` lọc danh sách độc lập với phần dựng lịch. `ui/js/results.js` giữ ô tìm kiếm và các hàng còn khớp, chia việc dựng hàng mới qua nhiều khung hình. Khi từ khóa đổi, phần việc còn lại cho từ khóa cũ bị hủy. Thời gian lấy mẫu ghế cập nhật riêng để không dựng lại vùng người dùng đang kéo thả hoặc thao tác. `ui/js/notifications.js` quản lý quyền thông báo trên trình duyệt và âm thanh.

## Khóa an toàn với cổng thật

- **Hủy và chuyển nhóm:** Kiểm soát bằng hai hằng số `REMOVE_TRANSFER_MANUAL_LOCKED_ON_REAL_PORTAL` (thao tác tay) và `REMOVE_TRANSFER_AUTO_LOCKED_ON_REAL_PORTAL` (tự động) trong `neu/adapter.py`, chỉ được mở qua thay đổi trực tiếp trong mã nguồn chứ không qua cấu hình runtime. Cả hai hằng số đều là `True` trong bản này.
- **Chế độ chỉ đọc (`--read-only`):** Vô hiệu hóa toàn bộ `WRITE_ENDPOINTS` ngay tại `PortalClient.check_allowed` trước khi chạm tới ngân sách request.
- **Tài khoản bị khóa / chặn IP:** Tự ngắt mạch khi nhận `403` liên tiếp hoặc sai thông tin đăng nhập `3` lần cho tới khi người dùng chủ động mở khóa.
