# DKTC_NEU

Ứng dụng chạy cục bộ trên máy cá nhân giúp sinh viên NEU soạn lịch học, canh ghế trống theo thời gian thực và gửi đăng ký trên cổng tín chỉ `tinchi.neu.edu.vn`.

> **Trạng thái hiện tại:** Toàn bộ luồng đọc (đăng nhập, đọc chương trình/học kỳ, danh mục môn, chỉ tiêu/trạng thái cổng, danh sách đã đăng ký) đã đối chiếu trực tiếp với cổng NEU thật. Các lệnh ghi chưa từng được thử trực tiếp trên cổng trường; tính năng hủy lớp và chuyển nhóm bằng cổng thật hiện **khóa cứng** trên nhánh chính (xem thêm trong nhánh `test_final` nếu cần thử nghiệm thực tế).

## Cài đặt và chạy (Windows)

Yêu cầu Python 3.11 trở lên. Chạy các lệnh sau trong PowerShell tại thư mục gốc dự án:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start.bat
```

Mặc định giao diện web mở tại `http://127.0.0.1:8788`.

Nếu muốn chạy thử hoàn toàn an toàn trên tài khoản thật (chỉ đọc dữ liệu, chặn mọi request ghi ở tầng `PortalClient`):

```powershell
.\.venv\Scripts\python.exe app.py --port 8788 --data-dir data-real --secret-store memory --read-only
```

Các tùy chọn khởi động khác của `app.py`: `--port`, `--data-dir`, `--api-base`, `--secret-store (keyring|memory)`, `--read-only`. Có thể dùng `supervise.py` để tự động khởi động lại tiến trình khi cần.

## Quy trình sử dụng nhanh

1. Đăng nhập tài khoản sinh viên, chọn chương trình đào tạo và học kỳ đang soạn.
2. Chọn các môn học trên lưới tuần hoặc từ danh mục để thêm vào kế hoạch (một lớp chính và danh sách dự phòng theo thứ tự ưu tiên), kèm hai mốc lịch đăng ký `18 -> 25` tín chỉ nếu có.
3. Chọn chế độ **Chỉ báo** để nhận thông báo khi có chỗ, hoặc bật **Tự đăng ký** (mặc định tắt) khi đã kiểm tra kỹ lịch và giới hạn tín chỉ.
4. Theo dõi kết quả ở tab **Nhật ký gửi**. Nếu có lệnh rơi vào trạng thái **Chưa xác nhận** (do timeout, chuyển đợt hoặc lỗi mạng), kiểm tra lại trực tiếp trên cổng trường trước khi mở khóa mục.

## Tài liệu kỹ thuật

- [Kiến trúc hệ thống](docs/ARCHITECTURE.md)
- [API cục bộ (REST & SSE)](docs/API.md)
- [Đặc tả cổng tinchi.neu.edu.vn](docs/PORTAL.md)
