# DKTC_NEU

DKTC_NEU chạy trên máy cá nhân, giúp sinh viên NEU xếp lịch học, theo dõi ghế trống và nhận báo khi có chỗ.
App có tùy chọn tự gửi đăng ký. Đây là dự án cá nhân đang phát triển. Bản hiện tại chưa được kiểm tra với cổng thật.

## Chạy trên Windows

Cần Python 3.11 trở lên. Chạy các lệnh sau trong PowerShell từ thư mục dự án.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start.bat
```

App mở trong trình duyệt tại [localhost:8788](http://localhost:8788/).

## Sử dụng

1. Đăng nhập và chọn học kỳ muốn soạn.
2. Bấm một ô trên lịch tuần để chọn lớp chính và lớp dự phòng. Kéo các mục để đổi thứ tự ưu tiên.
3. Dùng chế độ **Chỉ báo** để nhận thông báo. **Tự đăng ký** mặc định tắt và còn các lỗi đã biết khi gửi lệnh.
4. Xem **Nhật ký gửi** sau mỗi lần đăng ký. Với mục **Chưa xác nhận**, kiểm tra kết quả trước khi gửi lại.

Muốn hủy hoặc đổi lớp, dùng trực tiếp cổng của trường.

## Đọc mã nguồn

- [Kiến trúc](docs/ARCHITECTURE.md)
- [API của app](docs/API.md)
- [Tích hợp với cổng NEU](docs/PORTAL.md)
