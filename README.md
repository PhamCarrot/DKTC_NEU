# DKTC_NEU

DKTC_NEU là app chạy trên máy cá nhân để soạn thời khóa biểu, theo dõi ghế trống và gửi đăng ký lớp trên cổng tín chỉ NEU. Bạn có thể lưu một lớp chính và các lớp dự phòng cho mỗi mục, rồi sắp xếp theo thứ tự ưu tiên.

![Thời khóa biểu và kế hoạch đăng ký DKTC_NEU](docs/images/planner.png)

*Giao diện chạy với dữ liệu mô phỏng.*

Bản hiện tại phù hợp để soạn lịch, canh ghế và thử các luồng đăng ký. Việc gửi lệnh mới được kiểm trên cổng mô phỏng. Nếu thử đăng ký trên cổng thật, hãy theo dõi kết quả trực tiếp trên cổng. Nhánh `main` khóa hủy và chuyển lớp trên cổng thật.

Đây là dự án cá nhân, không thuộc Đại học Kinh tế Quốc dân và không được trường xác nhận. App đăng nhập và gửi yêu cầu tới cổng bằng tài khoản của bạn. Hãy xem quy định của trường về công cụ tự động trước khi dùng, và luôn đối chiếu kết quả đăng ký trên trang của trường.

## Cài đặt

Cần Python 3.11 trở lên.

### Windows

Chạy trong PowerShell tại thư mục dự án.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start.bat
```

Launcher mở `http://127.0.0.1:8788` sau khi app trả lời. Khi dùng tài khoản thật lần đầu, chạy trực tiếp ở chế độ chỉ đọc rồi mở địa chỉ trên.

```powershell
.\.venv\Scripts\python.exe app.py --read-only --secret-store memory
```

### macOS và Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py --read-only --secret-store memory
```

Mở `http://127.0.0.1:8788` trong trình duyệt. Dùng `--secret-store memory` nếu máy chưa có trình lưu bí mật tương thích với Python keyring. Với chế độ này, bạn phải nhập lại thông tin đăng nhập và thông tin gửi thông báo sau mỗi lần khởi động. Mỗi thư mục dữ liệu chỉ nên dùng với một tiến trình app. Quy trình macOS và Linux dựa trên lệnh chạy trực tiếp và chưa được kiểm trên các hệ điều hành đó.

## Soạn lịch và canh ghế

1. Đăng nhập rồi chọn đúng chương trình đào tạo và học kỳ.
2. Thêm lớp từ lưới tuần hoặc Danh mục. Xếp lớp chính và các lớp dự phòng. Nếu trường chia lịch đăng ký theo mức 18 và 25 tín chỉ, đặt hai mốc trong **Lịch đăng ký**.
3. Chọn **Chỉ báo** để theo dõi ghế. Muốn bot gửi đăng ký, chạy app ở chế độ cho phép gửi, chọn **Tự động** cho các mục cần gửi, bật công tắc **Tự đăng ký** và giữ app chạy. Công tắc mặc định tắt.
4. Xem kết quả trong **Nhật ký gửi**. Nếu lệnh hiện **Chưa xác nhận**, kiểm tra danh sách lớp trên cổng NEU trước khi thử lại.

![Danh mục lớp và thông tin ghế trong DKTC_NEU](docs/images/catalog.png)

Khi cổng đóng, danh mục có thể hiện số môn nhưng chưa có lớp. Khi cổng mở, app tải lại danh mục trống một lần. Nếu vẫn chưa thấy lớp, kiểm tra học kỳ và bấm **Làm mới danh mục**. Chỉ chọn lớp sau khi cổng trả mã lớp và lịch học.

## Thông báo Telegram và Discord

Mở **Cài đặt**. Điền token bot và chat ID cho Telegram, hoặc webhook cho Discord. Bật kênh tương ứng rồi bấm **Gửi tin thử** để kiểm tra nơi nhận.

## Tài liệu kỹ thuật

- [Kiến trúc hệ thống](docs/ARCHITECTURE.md)
- [API cục bộ](docs/API.md)
- [Đặc tả cổng tinchi.neu.edu.vn](docs/PORTAL.md)

## Giấy phép

[GNU Affero General Public License v3.0](LICENSE).
