# Đặc tả cổng tinchi.neu.edu.vn

**Đối chiếu lần cuối với cổng thật** · 12/2026

App đọc dữ liệu từ API của cổng tín chỉ NEU tại `https://tinchi-api.neu.edu.vn/api/`. `neu/adapter.py` khai báo các endpoint và trường dữ liệu. Mọi yêu cầu tới cổng đi qua `PortalClient` trong `neu/portal.py`. Phần đọc dựa trên phản hồi đã thấy khi cổng mở. Cấu trúc lệnh ghi lấy từ JavaScript của cổng và được kiểm thử bằng mô phỏng.

## Hạ tầng HTTP và xác thực

- `STATIC_HEADERS` trong `neu/adapter.py` khai báo `apikey`, `clientid: dtl`, `Referer`, `Origin` và `User-Agent` kiểu trình duyệt. Cổng trả HTTP `403` trước khi xét JWT nếu dùng `User-Agent` mặc định của thư viện HTTP Python.
- Đăng nhập gửi `username` và `password`. Phản hồi có 9 trường. App lấy JWT từ `Token` rồi gửi trong `Authorization: Bearer <token>`. Token quan sát được có hạn 2 giờ. Đăng nhập lại khi token còn hiệu lực có thể trả cùng token.
- Nếu thiếu token hoặc token hết hạn, cổng trả HTTP `401` với thân rỗng và `WWW-Authenticate: Bearer`. `PortalClient` tắt tự theo chuyển hướng.

## API đọc

| Dữ liệu | Method và endpoint | Ghi chú |
| --- | --- | --- |
| Đăng nhập | `POST Authen/Authenticate` | `SingleFlightAuth` gom các lần xin token đồng thời. |
| Chương trình, loại hình và học kỳ | `GET Authen/GetAllStudyProgramRegist`, `GET Authen/GetAllStudyType`, `GET Schedule/GetAllYearStudyAndTerm` | Dữ liệu để chọn chương trình và kỳ. |
| Trạng thái đợt và quota | `GET Regist/GetRegistSemesterCreditQuota` | Nhận `StudyProgramID`. |
| Danh mục | `POST Regist/GetAllClassAllowRegist` | App đọc các loại trong `CATALOG_TYPES`. Loại `NCT` cần từ khóa ở `ReqParam5`, nếu thiếu cổng trả HTTP `400`. App không tự tải loại này. |
| Danh sách lớp và ghế | `POST Regist/GetAllScheduleUnitAllowRegist` | Đọc theo `StudyUnitID`. |
| Lớp đã đăng ký | `POST Regist/GetAllClassRegisted` | `ReqParam1` là `RandID` hoặc mã người dùng. `ReqParam2` là `IdDot`. Trả `{Rows, Reval}`. |
| Tiền kiểm đăng ký | `POST Regist/CheckExitsRegist` | Nhận mảng chứa đối tượng lớp. Trả `IsConflict`, `IsFull` và `Message`. |
| Tiền kiểm chuyển nhóm | `POST Regist/CheckExitsRegistChange` | Đọc trước khi chuyển lớp cùng môn. |

## Dữ liệu đã đối chiếu trên cổng thật

- Quota có 36 trường, gồm `IdDot`, `YearStudy`, `TermID`, `BeginDate` và `EndDate` theo dạng `MM/DD/YYYY HH:mm:ss`. Các cờ `RegistAble`, `IsInsert`, `IsDelete`, `IsTranfer` và `isChanDSSVDK` có dạng boolean hoặc `0`/`1`. App báo `not_open_yet` nếu `isChanDSSVDK` bật hoặc một trong hai cờ `RegistAble`, `IsInsert` tắt. `MainTermMaxCredits` trả `100` trong dữ liệu đã xem, nên app dùng lịch tín chỉ đã đặt để quyết định mức 18 hoặc 25.
- Mỗi dòng trong `Rows` có 17 trường. `ScheduleStudyUnitID` là mã lớp và `CurriculumID` là mã môn. Các dòng này thiếu `RegistType`, `YearStudy` và `TermID`. Để hủy hoặc chuyển nhóm, cả cờ trong quota và cờ tương ứng trên dòng lớp đều phải bật.
- Môn đã đăng ký có thể vắng khỏi danh mục nhưng vẫn đọc được các lớp qua `StudyUnitID`. Nếu chưa xác định loại đăng ký, API cục bộ trả `regist_type: null`. Khi danh sách lớp trả `Credits: 0.0`, app lấy tín chỉ từ danh mục hoặc `Rows`. Bot chỉ tự gửi khi đã xác định được số tín chỉ.
- `Schedules` rỗng hoặc chỉ có khoảng trắng nghĩa là lớp không có giờ học cố định. Nếu chuỗi có nội dung nhưng app không đọc được, app chặn gửi tự động vì chưa biết có trùng lịch hay không.
- Tiền kiểm trả `IsFull: true` khi lớp hết ghế. `IsConflict` là `false` trong các ca đã quan sát. App tự so lịch và kiểm môn trùng trước khi gửi.

## Cấu trúc lệnh ghi theo JavaScript của cổng

| Thao tác | Endpoint | Dữ liệu |
| --- | --- | --- |
| Đăng ký hoặc chuyển nhóm | `POST Regist/RegistScheduleStudyUnit` | Query có `TurnID`, `StudyProgramID`, `RegistType` và `Action` là `REGIST` hoặc `CHANGE`. Thân yêu cầu là mảng chứa đối tượng lớp. |
| Hủy lớp | `POST Regist/RemoveScheduleStudyUnit` | Query có `TurnID` và `StudyProgramID`. Thân yêu cầu là một đối tượng lấy từ `Rows`. |

JavaScript của cổng ghép lớp cha và lớp con thành một cặp. App nhận diện qua `NumberOfChilds`, `ParentID` hoặc `ParentScheduleStudyUnitID` và chặn gửi các lớp này trong khi chờ kiểm chứng.

### Cách app xử lý lỗi và chuyển đợt

- Sau lời từ chối chưa nhận diện được, app có thể gọi `CheckExitsRegist` để biết lớp đã hết ghế hay chưa. Trong luồng tự động, trường hợp lớp chưa đầy có tối đa ba lần thử lại cách nhau một giây. Phản hồi chưa rõ lệnh có hiệu lực hay không đi vào đối soát.
- Nếu `IdDot` đổi trong cùng học kỳ và không có lệnh Chưa xác nhận, app chuyển sang đợt mới. Các trường hợp còn lại chờ người dùng xác nhận.

## Còn cần kiểm tra trên cổng thật

- Phản hồi sau khi đăng ký, hủy hoặc chuyển lớp và thời gian để danh sách đã đăng ký cập nhật.
- Hành vi khi cổng đóng hẳn. HTTP `204` từ quota và `Rows` rỗng từ danh sách đã đăng ký vẫn là giả định. Việc đọc danh mục kỳ mới trước giờ mở cũng cần kiểm tra.
- Giới hạn yêu cầu và độ trễ khi nhiều sinh viên đăng ký cùng lúc.

## Riêng tư dữ liệu và log chẩn đoán

Log đăng nhập trong `neu/auth.py` bỏ mã sinh viên và mật khẩu. Bảng `evidence` lưu các trường quota được phép cùng loại lỗi đã chuẩn hóa. Trước khi chia sẻ `app.log`, hãy kiểm tra lại token, thông tin sinh viên và webhook.
