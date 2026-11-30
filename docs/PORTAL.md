# Tích hợp với cổng NEU

`neu/adapter.py` giữ tên endpoint và trường dữ liệu của cổng NEU. `neu/portal.py` kiểm tra host, phương thức và
endpoint trước khi gửi request. Dưới đây là các phần app đang dựa vào. Thông tin đến từ những lần quan sát ở bản cũ.
Bản hiện tại chưa được kiểm tra với cổng thật.

## Những endpoint chính

| Việc | Endpoint |
| --- | --- |
| Đăng nhập | `POST Authen/Authenticate`. App đọc JWT từ `Token` và gửi qua header `Authorization: Bearer` |
| Kiểm tra đợt đăng ký | `GET Regist/GetRegistSemesterCreditQuota`. Đã quan sát HTTP 204 khi cổng đóng |
| Đọc danh mục và ghế | `POST Regist/GetAllClassAllowRegist`, `POST Regist/GetAllScheduleUnitAllowRegist` |
| Kiểm tra trước và gửi đăng ký | `POST Regist/CheckExitsRegist`, `POST Regist/RegistScheduleStudyUnit` |
| Đọc lại kết quả | `POST Regist/GetAllClassRegisted`. App đọc các lớp từ `Rows` |

`IdDot`, `YearStudy` và `TermID` cho biết đợt và học kỳ. App dùng `RegistAble` và `IsInsert` khi xét quyền
đăng ký. `Schedules` là chuỗi chứa ca, tiết và tuần học. Nếu không đọc được chuỗi này, app đánh dấu lớp và tránh
chọn nó cho đường tự động.

## Điều còn thiếu

- Thời điểm quota đổi so với giờ mở cổng, lỗi trả về khi lớp đầy hoặc trùng lịch (H8), và thời gian lớp hiện trong
  `Rows` sau khi gửi.
- Mẫu request hủy lớp (H4) và chuyển lớp (H5). Hai thao tác này đang khóa với cổng NEU.
- Giới hạn request và độ trễ khi có nhiều người đăng ký cùng lúc.

## Dữ liệu và log

Bảng `evidence` trong `neu.db` lưu lần quota đổi và phản hồi từ chối. Khi chia sẻ log, xóa token, tên, mã sinh viên
và các trường nhận dạng từ URL, body và phản hồi. Các giới hạn của app nằm ở [tài liệu kiến trúc](ARCHITECTURE.md).
