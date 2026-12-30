# Lộ trình theo hành trình nhân sự

Làm lần lượt từng chặng. Một chặng chỉ xong khi: thao tác được hoàn toàn qua MCP, có đủ quyền truy cập / chức năng / dữ liệu
(ép bằng RLS), có nhật ký, và có test cho cả người được phép lẫn không được phép.

| # | Chặng | Nội dung | Trạng thái |
|---|---|---|---|
| 0 | Nền tảng | Tổ chức, hồ sơ, phân quyền, duyệt hai người, nhật ký, hợp đồng, lương, nghỉ phép | Xong |
| 1 | Onboarding | Mẫu checklist, giao việc cho nhân viên / quản lý / nhân sự / đơn vị, theo dõi hạn, kiểm tra hồ sơ còn thiếu | Xong |
| 2 | Thử việc | Tối đa 2 tháng; mục tiêu; quản lý trực tiếp trình, giám đốc nhân sự review, tổng giám đốc phê duyệt; theo dõi hợp đồng chính thức | Xong |
| 3 | Làm việc hằng ngày | ETL chấm công từ database SQL Server, MySQL, PostgreSQL (và nguồn giả lập để thử), ca, bảng công, giải trình và trừ công, làm thêm giờ ba bước | Xong; cần nối với máy chấm công của công ty khi triển khai |
| 4 | Trả lương | Kỳ 19–18, công + phép + lương, BHXH, thuế TNCN, ba bước duyệt, khoá kỳ, phiếu lương cá nhân | Xong; tiền làm thêm giờ để sau |
| 5 | Phát triển | Đánh giá nửa năm A/B/C gom dần lên, đề xuất tăng lương/bậc | Xong; đào tạo sẽ tích hợp từ hệ thống khác |
| 6 | Thay đổi vị trí | Điều chuyển và bổ nhiệm có ngày hiệu lực, 6 tháng thử thách, thang bậc lương cấu hình được, tăng lương/bậc ba bước | Xong; khen thưởng, kỷ luật, gia hạn hợp đồng chưa làm |
| 7 | Nghỉ việc | Đơn nghỉ việc, báo trước theo luật, bàn giao tài sản/công việc/công nợ, chuyển đội, quyết toán theo luật | Xong; trợ cấp thôi việc, phỏng vấn nghỉ việc chưa làm |

Phần dùng chung, không thuộc riêng chặng nào:

| Nội dung | Trạng thái |
|---|---|
| Nhập hàng loạt hồ sơ và lương từ Excel | Xong |
| Triển khai Google Cloud, đăng nhập Microsoft 365 ([DEPLOY.md](DEPLOY.md)) | Có kịch bản cài đặt và lệnh soát cấu hình `hrm check` |
| Màn hình vận hành và agent đo máy chủ ([OPERATIONS.md](OPERATIONS.md)) | Xong |
| Tài khoản `system` (vai trò `SYSTEM_ADMIN`) để dựng bộ máy quản trị ban đầu | Xong |
| Chạy trong mạng nội bộ: trang đăng nhập bằng tài khoản Windows hoặc tài khoản HRM, tiện ích Claude Desktop ([INTERNAL.md](INTERNAL.md)) | Bản thử nghiệm, chỉ dùng dữ liệu mẫu; việc còn lại ở mục *Chưa có* của tài liệu đó |
| Chạy thử trên laptop ([LAPTOP.md](LAPTOP.md)) | Xong |

Các quy tắc theo luật lao động, BHXH và thuế (thời gian thử việc tối đa, hệ số làm thêm, thời hạn báo trước, quyết toán...) phải được
nhân sự/pháp chế xác nhận bằng văn bản trước khi lập trình ở chặng 2, 3, 4 và 7.

## Quy tắc đã chốt

- **Thử việc:** tối đa 2 tháng cho mọi chức danh; quản lý trực tiếp trình, giám đốc nhân sự review, tổng giám đốc phê duyệt.
  *Cần pháp chế xác nhận:* Điều 25 Bộ luật Lao động 2019 giới hạn theo ngày và theo nhóm công việc (60 ngày với công việc cần trình độ cao đẳng
  trở lên, ngắn hơn với các nhóm khác), trong khi 2 tháng theo lịch có thể dài 61 hoặc 62 ngày.
- **Ca làm việc:** một ca mặc định 08:00–17:00; có thể tạo và phân ca đặc biệt.
  *Đang giả định, cần xác nhận:* nghỉ trưa 12:00–13:00 không tính công; làm từ thứ hai đến thứ sáu.
- **Giải trình công:** nhân viên tự giải trình trước ngày 17, quản lý hoặc giám đốc nhân sự duyệt. Không được duyệt: vào sau 8:30 hoặc ra trước 16:30 (hoặc quên chấm một lần)
  trừ nửa công; vi phạm cả hai mốc phải nghỉ phép bù, không có phép thì trừ một công.
  *Cần pháp chế xác nhận:* Điều 127 Bộ luật Lao động 2019 cấm phạt tiền, cắt lương thay cho xử lý kỷ luật; trừ nửa ngày lương khi thời gian vắng thực tế
  ngắn hơn nửa ngày có thể bị coi là vi phạm.
- **Phép năm:** 12 ngày, cộng 1 ngày mỗi 3 năm công tác (luật yêu cầu tối thiểu mỗi 5 năm).
- **Làm thêm giờ:** quản lý trực tiếp trình, giám đốc nhân sự review, tổng giám đốc duyệt.
  *Cần pháp chế xác nhận:* ngưỡng cảnh báo 40 giờ/tháng, 200 giờ/năm (Điều 107 Bộ luật Lao động 2019, có trường hợp được tới 300 giờ/năm)
  và cách ghi nhận sự đồng ý của người lao động; hiện hệ thống chỉ cảnh báo, không chặn.
- **Kỳ lương:** từ 19 tháng trước đến 18 tháng này, trả chậm nhất ngày 25; đủ công trả đủ tiền; chuyên viên lương trình, giám đốc nhân sự review,
  tổng giám đốc duyệt. Tiền làm thêm giờ chưa tính.
  *Đang giả định, cần xác nhận:* công ty ở vùng I; phụ cấp đều chịu thuế và đóng bảo hiểm.
- **Bảo hiểm, thuế:** theo luật. Số liệu nạp ban đầu lấy từ các trang tổng hợp (12/2026), **kế toán phải đối chiếu văn bản gốc trước khi trả lương thật**:
  người lao động đóng 8% + 1,5% + 1%, công ty 17,5% + 3% + 1%; trần 20 lần mức tham chiếu 2.530.000 (BHXH, BHYT) và 20 lần lương tối thiểu vùng (BHTN,
  vùng I 5.310.000, từ 1/1/2027 là 5.700.000); giảm trừ 15,5 triệu và 6,2 triệu/người phụ thuộc; biểu thuế 5 bậc 5–35%;
  hợp đồng dưới 3 tháng (gồm thử việc) khấu trừ 10% khi từ 5 triệu mỗi lần trả; hợp đồng thử việc không đóng bảo hiểm;
  từ 14 ngày làm việc không hưởng lương trong tháng dương lịch thì không đóng tháng đó.
- **Đánh giá định kỳ:** nửa năm một lần, thang A/B/C; tự đánh giá → quản lý trực tiếp → gom dần lên theo tuyến → giám đốc nhân sự → tổng giám đốc;
  là căn cứ đề xuất tăng lương, tăng bậc. *Đang giả định:* A vượt, B đạt, C chưa đạt; không giới hạn tỷ lệ A; loại C không được đề xuất tăng.
- **Lương, thang bậc:** thang bậc cấu hình qua MCP; chuyên viên lương trình, giám đốc nhân sự review, tổng giám đốc duyệt.
- **Điều chuyển, bổ nhiệm:** quản lý trực tiếp trình, giám đốc nhân sự review, tổng giám đốc duyệt; bổ nhiệm thử thách 6 tháng.
  *Đang giả định:* không đạt thì về vị trí cũ; trình kết quả đạt từ 30 ngày trước khi hết hạn; không gia hạn thử thách.
  *Cần pháp chế xác nhận:* đổi công việc hoặc chức danh so với hợp đồng cần thoả thuận với người lao động (Điều 29, 33 Bộ luật Lao động 2019);
  hệ thống chưa ghi nhận sự đồng ý và phụ lục hợp đồng.
- **Nghỉ việc:** nhân viên nộp đơn, quản lý trực tiếp xác nhận, giám đốc nhân sự review, tổng giám đốc duyệt; báo trước theo luật, thiếu thì cảnh báo.
  Bàn giao tài sản, công việc, công nợ. Quyết toán theo luật: trả tiền phép chưa nghỉ, trả trong 14 ngày làm việc, ba bước duyệt như bảng lương.
- **Nhập ban đầu:** hồ sơ và lương là hai danh sách riêng; hồ sơ do giám đốc nhân sự duyệt, lương đi đủ ba bước.
- **Triển khai:** Google Cloud; đăng nhập Microsoft 365; chấm công đọc từ database, mỗi giờ một lần từ 8:10 đến 22:10. Dùng thử với nhóm 5–10 người.
  Bản chạy trong mạng nội bộ đang thử nghiệm song song; chưa có nhập lại mật khẩu khi duyệt nên chưa dùng cho dữ liệu thật.
- **Màn hình vận hành:** trang web chỉ xem, tách khỏi MCP, nối thẳng database qua lớp logic riêng: tổng nhân sự, nhân sự mới, truy cập trong ngày, CPU/RAM/ổ đĩa
  của máy chủ. Ngưỡng cảnh báo: CPU và RAM 90%, ổ đĩa 80/90/95%. Người xem: IT Admin (vai trò `OPERATOR`). Máy chấm công chạy Windows, cài agent PowerShell. Xem [OPERATIONS.md](OPERATIONS.md).
