# Đặc tả cổng tinchi.neu.edu.vn

App đọc danh mục, quota và lớp đã đăng ký từ API của cổng tín chỉ NEU tại `https://tinchi-api.neu.edu.vn/api/`. `neu/adapter.py` khai báo các endpoint và trường dữ liệu. Mọi yêu cầu tới cổng đều đi qua `PortalClient` trong `neu/portal.py`.

## Hạ tầng HTTP và xác thực

- **Header bắt buộc:** Mọi request tới API NEU đều phải gắn bộ `STATIC_HEADERS` trong `neu/adapter.py` gồm `apikey`, `clientid: dtl`, `Referer` và `Origin` là `https://tinchi.neu.edu.vn/`, cùng chuỗi `User-Agent` kiểu trình duyệt (`Mozilla/5.0 ...`). Nếu dùng `User-Agent` mặc định của thư viện HTTP Python, lớp WAF của cổng trả thẳng `403 Access denied!.` trước khi kiểm tra JWT.
- **Đăng nhập:** `POST Authen/Authenticate` nhận `{"username", "password"}`, trả về 9 trường trong đó JWT nằm ở `Token` (thời hạn sống 2 giờ), được đính kèm dưới dạng `Authorization: Bearer <token>`. Gọi đăng nhập lại khi token còn hiệu lực vẫn nhận về cùng một token dùng bình thường.
- **Thiếu hoặc hết hạn token:** Trả HTTP `401` kèm body rỗng và header `WWW-Authenticate: Bearer`.
- **Chuyển hướng (`3xx`):** `PortalClient` đặt `follow_redirects=False` để chặn gửi mù nếu máy chủ điều hướng bất thường.

## Bảng endpoint sử dụng

| Chức năng | Method & Endpoint | Ghi chú tham số / hành vi |
| --- | --- | --- |
| Đăng nhập | `POST Authen/Authenticate` | Chỉ gọi qua đường đọc một luồng của `SingleFlightAuth` |
| Chương trình, loại hình, năm/kỳ | `GET Authen/GetAllStudyProgramRegist`, `GET Authen/GetAllStudyType`, `GET Schedule/GetAllYearStudyAndTerm` | Tải một lần sau đăng nhập để dựng bộ lọc chọn kỳ |
| Trạng thái đợt & quota | `GET Regist/GetRegistSemesterCreditQuota` | Tham số `StudyProgramID` |
| Danh mục môn mở đăng ký | `POST Regist/GetAllClassAllowRegist` | Kéo các loại hình trong `CATALOG_TYPES` (bỏ qua loại hình `NCT`) |
| Danh sách lớp & ghế trống của môn | `POST Regist/GetAllScheduleUnitAllowRegist` | Đọc theo `StudyUnitID`, trả kết quả cho mọi loại hình hợp lệ |
| Lớp đã đăng ký hiện tại | `POST Regist/GetAllClassRegisted` | Nhận `ReqParam1` (`RandID` hoặc ID người dùng) và `ReqParam2` (`IdDot`), trả về `{Rows, Reval}` |
| Tiền kiểm đăng ký | `POST Regist/CheckExitsRegist` | Body là mảng `[đối_tượng_lớp]`; trả `IsConflict`, `IsFull`, `Message` |
| Tiền kiểm chuyển nhóm | `POST Regist/CheckExitsRegistChange` | Endpoint đọc dùng trước khi gửi lệnh đổi lớp cùng môn |
| Gửi đăng ký / chuyển nhóm | `POST Regist/RegistScheduleStudyUnit` | Query gồm `TurnID`, `Action` (`REGIST` hoặc `CHANGE`), `StudyProgramID`, `RegistType`; body là `[đối_tượng_lớp]` |
| Gửi hủy lớp | `POST Regist/RemoveScheduleStudyUnit` | Query gồm `TurnID`, `StudyProgramID`; body là **một object** lấy trực tiếp từ `Rows` (không bọc mảng, không kèm `Action`/`RegistType`) |

## Những gì đã thấy khi đọc cổng thật

Các ghi nhận dưới đây lấy từ phiên đọc ngày 01/12/2026, đợt 164.

- **Cấu trúc `Quota` (36 trường):** Có `IdDot`, `YearStudy`, `TermID`, chuỗi thời gian `BeginDate`/`EndDate` theo định dạng `MM/DD/YYYY HH:mm:ss` và các cờ `RegistAble`, `IsInsert`, `IsDelete`, `IsTranfer`, `isChanDSSVDK` (dạng bool hoặc `0`/`1`). Khi `isChanDSSVDK` bật, `RegistAble` tắt hoặc `IsInsert` tắt, app báo `not_open_yet`. Lưu ý: `MainTermMaxCredits` luôn trả `100` nên phía cổng không cung cấp ngưỡng trần thực tế `18` hay `25` tín chỉ.
- **Loại hình `NCT`:** Bắt buộc gửi từ khóa tìm kiếm trong `ReqParam5`; nếu để rỗng cổng trả HTTP `400`. App bỏ qua không tự kéo loại hình này (`SEARCH_ONLY_TYPES`).
- **Danh sách lớp đã đăng ký (`Rows`, 17 trường):** Mã lớp học phần nằm ở `ScheduleStudyUnitID`, mã môn nằm ở `CurriculumID`, không có `RegistType`, `YearStudy`, `TermID`. Mỗi dòng có cờ quyền riêng `IsDelete` và `IsTranfer`; thao tác hủy hoặc chuyển nhóm chỉ hợp lệ khi cờ tổng trong `Quota` và cờ của chính dòng đó đều bật.
- **Môn đã đăng ký bị ẩn khỏi danh mục:** Một số môn sinh viên đã đăng ký không xuất hiện trong `GetAllClassAllowRegist` của loại hình nào, nhưng vẫn đọc được danh sách lớp qua `GetAllScheduleUnitAllowRegist` bằng `StudyUnitID` và lấy được số tín chỉ từ `Rows` hoặc lựa chọn đã lưu trong kế hoạch. Với lớp ẩn chưa xác định loại đăng ký, app lưu chuỗi rỗng trong cache và trả `regist_type: null` qua API.
- **Số tín chỉ trong danh sách lớp:** Trường `Credits` ở từng dòng lớp của `GetAllScheduleUnitAllowRegist` có thể bằng `0.0`; tín chỉ chuẩn phải lấy từ cây danh mục hoặc từ `Rows`. Ở đường tự động, lớp chưa rõ số tín chỉ bị chặn gửi.
- **Lớp không có lịch cố định (`Schedules` rỗng):** Các môn như khóa luận/thực tập có `Schedules` là chuỗi rỗng hoặc toàn khoảng trắng; app coi đây là lớp không có giờ học cố định nên không thể trùng lịch. Ngược lại, chuỗi có nội dung mà bộ phân tích không đọc được định dạng vẫn bị chặn theo quy tắc an toàn.
- **Lớp cha – lớp con (`NumberOfChilds > 0` hoặc có `ParentID` / `ParentScheduleStudyUnitID`):** Theo JS của cổng NEU, các lớp này phải đăng ký theo cặp `[lớp cha, lớp con]`. Để đảm bảo an toàn khi chưa có mẫu phản hồi thật, app phát hiện và chặn gửi cả tay lẫn tự động.
- **Hạn chế của `CheckExitsRegist`:** Endpoint này trả `IsFull: true` kèm thông điệp `"Lớp học phần đã đủ số lượng"` khi hết chỗ, nhưng **không** kiểm tra trùng lịch hay trùng môn cho sinh viên (`IsConflict` luôn `false` trên các ca kiểm thực tế). Bộ kiểm tra trùng lịch cục bộ trong app vì vậy là lớp bảo vệ duy nhất.
- **Xử lý thông điệp từ chối:** Ngoài mẫu `"da du so luong"`, nếu lệnh ghi bị từ chối bằng một thông điệp lạ, app tự gọi lại `CheckExitsRegist` để xác định xem lớp đã đầy hay chưa; ở đường tự động, nếu chưa đầy thì thử lại tối đa 3 lần (cách nhau 1 giây) trước khi dừng lựa chọn đó.
- **Đổi `IdDot` khi đang mở:** Nếu `IdDot` thay đổi trong cùng một học kỳ đang soạn và không có lệnh `unconfirmed` đang treo, `GateTracker` báo tin và chuyển tiếp sang đợt mới; trường hợp khác vẫn khóa chờ người dùng xác nhận thủ công.

<a id="những-điểm-còn-ở-dạng-giả-định-chưa-quan-sát-trực-tiếp"></a>

## Còn cần kiểm tra trên cổng thật

- App dựng lệnh `RegistScheduleStudyUnit` và `RemoveScheduleStudyUnit` theo JavaScript của cổng. Cần quan sát phản hồi lệnh thật và đo thời gian để lớp mới hiện trong `Rows` sau khi gửi.
- Khi cổng đóng hẳn, HTTP `204` từ `GetRegistSemesterCreditQuota` và `Rows` rỗng từ `GetAllClassRegisted` vẫn là giả định. Cần kiểm tra thêm khả năng đọc danh mục kỳ mới trước giờ mở.
- Phiên chỉ đọc ngày 01/12/2026 chạy 92 phút với khoảng 3 yêu cầu mỗi giây và không gặp HTTP `403` hoặc `429`. Tải đúng giờ sinh viên vào đăng ký vẫn chưa được đo.

## Riêng tư dữ liệu và log chẩn đoán

- Log đăng nhập tại `neu/auth.py` không ghi mã sinh viên hay mật khẩu.
- Bảng `evidence` lưu một tập trường quota cho phép và mô tả từ chối chuẩn hóa theo loại lỗi; không lưu nội dung phản hồi thô.
- Nếu cần chia sẻ log `app.log` hoặc trích xuất lỗi, luôn kiểm tra lại để loại bỏ token, thông tin sinh viên và webhook cá nhân.
