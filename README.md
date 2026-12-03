# DKTC_NEU

DKTC_NEU giúp bạn soạn thời khóa biểu, theo dõi ghế trống và đăng ký lớp trên cổng tín chỉ NEU. App chạy trên máy của bạn và lưu kế hoạch theo từng học kỳ.

Đường đọc khi cổng mở đã được đối chiếu với dữ liệu thật. Các luồng gửi đăng ký mới được kiểm trên cổng mô phỏng. Lần đầu dùng tài khoản thật, hãy thử ở chế độ chỉ đọc. Hủy và chuyển lớp trên cổng NEU đang bị khóa.

## Cài đặt và chạy (Windows)

Yêu cầu Python 3.11 trở lên. Chạy các lệnh sau trong PowerShell tại thư mục gốc dự án:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start.bat
```

Mặc định giao diện web mở tại `http://127.0.0.1:8788`.

Để dùng tài khoản thật ở chế độ chỉ đọc, chạy lệnh dưới đây. `PortalClient` sẽ chặn các request ghi.

```powershell
.\.venv\Scripts\python.exe app.py --port 8788 --data-dir data-real --secret-store memory --read-only
```

Các tùy chọn khởi động khác của `app.py`: `--port`, `--data-dir`, `--api-base`, `--secret-store (keyring|memory)`, `--read-only`. Có thể dùng `supervise.py` để tự động khởi động lại tiến trình khi cần.

## Soạn lịch và đăng ký

1. Đăng nhập bằng tài khoản sinh viên rồi chọn đúng chương trình đào tạo và học kỳ.
2. Thêm lớp từ lưới tuần hoặc Danh mục. Mỗi mục có một lớp chính và các lớp dự phòng xếp theo thứ tự bạn muốn. Nếu trường chia đợt theo mức 18 và 25 tín chỉ, đặt hai mốc trong **Lịch đăng ký**.
3. Mục **Chỉ báo** theo dõi ghế trống. Để bot gửi lệnh, chọn **Tự động** cho từng mục, bật công tắc **Tự đăng ký** và giữ app chạy. Công tắc này mặc định tắt.
4. Xem kết quả trong **Nhật ký gửi**. Với lệnh **Chưa xác nhận**, hãy kiểm tra danh sách lớp trên cổng NEU trước khi thử lại. Nếu app báo lệnh cũ thiếu chương trình học, xác nhận kết quả của từng lệnh trong Nhật ký gửi.

## Tài liệu kỹ thuật

- [Kiến trúc hệ thống](docs/ARCHITECTURE.md)
- [API cục bộ (REST & SSE)](docs/API.md)
- [Đặc tả cổng tinchi.neu.edu.vn](docs/PORTAL.md)
