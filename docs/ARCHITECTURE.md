# Kiến trúc

App là một tiến trình Python chạy trên `127.0.0.1`. Flask phục vụ giao diện trong `ui/`. Trình duyệt dùng
[API của app](API.md) để đọc và sửa dữ liệu, rồi nghe SSE để cập nhật ghế và trạng thái đăng ký.

## Bắt đầu từ đâu

| File | Phần việc |
| --- | --- |
| `app.py`, `supervise.py` | Chạy Flask, khóa thư mục dữ liệu và khởi động lại app nếu tiến trình thoát |
| `neu/api.py`, `neu/engine/runtime.py` | Route của Flask, phiên đăng nhập, kế hoạch và trạng thái app |
| `neu/engine/watch.py`, `neu/engine/gate.py`, `neu/semester.py` | Theo dõi ghế, đọc quota và xác định cổng mở đúng học kỳ |
| `neu/engine/decide.py`, `neu/engine/swap.py`, `neu/mutations.py` | Chọn lớp, xếp lệnh và giữ chỗ theo môn, lịch và tín chỉ |
| `neu/engine/execute.py`, `neu/engine/sync.py`, `neu/registrar.py` | Ghi lệnh, gửi request và đọc lại kết quả |
| `neu/adapter.py`, `neu/portal.py`, `neu/auth.py`, `neu/engine/budget.py` | Tên trường của cổng NEU, endpoint được phép, token và giới hạn request |
| `neu/schedule.py` | Đọc ca và tuần học để kiểm tra trùng lịch |
| `neu/store.py`, `neu/statefiles.py`, `neu/secrets.py` | SQLite, cảnh báo trong file và bí mật trong Windows Credential Manager |
| `neu/notify/browser.py`, `neu/notify/hub.py`, `neu/notify/errors.py`, `neu/discord.py` | SSE, hàng đợi Telegram và Discord |

## Một lệnh đăng ký đi qua đâu

Kế hoạch gắn với học kỳ đang chọn. App chỉ canh các môn trong kế hoạch và kiểm tra quota trước khi gửi.
Lệnh có thể đến từ nút đăng ký tay hoặc một mục tự động khi công tắc chung bật. Giới hạn mặc định là 10 request/giây.

`WriteExecutor` ghi lệnh vào SQLite trước khi gửi qua `PortalClient`. Sau đó app đọc lại các lớp đã đăng ký.
`verified` nghĩa là đã thấy kết quả, `rejected` là bị từ chối, `blocked` là lệnh bị chặn và `unconfirmed` là chưa
rõ kết quả. App giữ mục ở trạng thái chờ đối soát sau timeout, redirect hoặc 5xx để tránh gửi lại mù.

## Dữ liệu trên máy

- `settings`, `sync_state`, `courses`, `classes` giữ cài đặt, mốc đồng bộ và danh mục.
- `plan_items`, `plan_options`, `registered` giữ kế hoạch và các lớp đã đăng ký.
- `attempts`, `seat_events`, `evidence` giữ lịch sử lệnh, thay đổi số ghế và thông tin cần xem khi có lỗi.

Mặc định SQLite nằm ở `data/neu.db`. App giữ hai bản backup. Log ở `data/logs/app.log`. Mật khẩu và các token thông
báo được lưu riêng bằng Windows Credential Manager.

## Giao diện

`ui/js/api.js` là nơi giao diện gọi backend. `ui/js/app.js` nhận SSE và cập nhật từng vùng. Nếu sửa cách hiển
thị thời gian cập nhật ghế, dùng `tickAges` để danh sách không bị render lại liên tục khi người dùng kéo thả.

## Giới hạn đã biết

- Công tắc tự đăng ký có thể đổi trong lúc một lệnh đã qua bước kiểm quyền đang chờ lượt gửi.
- Hai lệnh khác môn có thể cùng vượt qua bước kiểm tín chỉ trước khi cả hai được ghi vào sổ giữ chỗ.
- App có thể dùng dữ liệu của đợt mới để đối soát một lệnh từ đợt cũ.
- Hủy và chuyển lớp bị khóa ở backend khi dùng cổng NEU.
