# Màn hình vận hành

Trang web **chỉ xem** cho người trực hệ thống, tự làm mới mỗi phút. Không có nút thao tác; mọi thay đổi vẫn làm trong Claude hoặc trên máy chủ.

| Phần | Nội dung |
|---|---|
| Việc cần chú ý | Máy chủ MCP không gọi được, máy chủ mất liên lạc hoặc quá tải, lỗi hệ thống trong 24 giờ, một người bị từ chối nhiều lần, chấm công không đồng bộ, database thiếu bản nâng cấp, không đọc được số liệu Google Cloud |
| Nhân sự | Tổng số đang làm; vào làm tháng này; hồ sơ mới nhập trong 7 ngày; người có ngày vào làm trong tương lai; biểu đồ 12 tháng |
| Máy chủ | CPU, RAM, ổ đĩa hiện tại, cao nhất và diễn biến trong 24 giờ |
| Truy cập hôm nay | Tên, tài khoản, lần đầu, gần nhất, số lượt, số lần bị từ chối |

Ngưỡng báo: CPU trung bình 15 phút từ 90%; RAM từ 90%; ổ đĩa từ 80%, 90%, 95%; máy có agent im lặng quá 5 phút;
một người bị từ chối từ 20 lần trong ngày; chấm công quá 3 giờ chưa đồng bộ được (trước 11 giờ sáng: quá 13 giờ, vì ban đêm không chạy), hoặc lần chạy gần nhất bị lỗi.
Phần chấm công chỉ được theo dõi khi `HR_ATTENDANCE_SOURCE` có giá trị.

## Phân quyền

- Vào được khi tài khoản có vai trò `OPERATOR`. Gán trong Claude bằng `role_assign_propose`, cần người khác duyệt; hoặc `SYSTEM_ADMIN` gán thẳng cho tài khoản do mình tạo. Quyền được kiểm lại ở mỗi lần tải:
  khoá tài khoản hoặc thu vai trò có hiệu lực ngay. Mỗi lần đăng nhập, kể cả bị từ chối, được ghi vào nhật ký.
- Phiên dài tối đa 8 giờ. Đăng xuất vô hiệu phiên ngay ở máy chủ, kể cả khi cookie đã bị chép đi.
- `hrm ops` nối thẳng database bằng role `hr_ops`. Role này không đọc được bảng nào, chỉ gọi được các hàm `hr.ops_*`, nên không lấy được hồ sơ, lương hay CCCD.
- Danh sách truy cập có tên nhân viên và giờ họ dùng hệ thống: vai trò này chỉ dành cho IT Admin.

## Chạy thử trên máy

Cần `HR_OPS_DB_URL` trong `.env`, xem `.env.example`. Đã cài bản thử trên laptop thì chỉ cần `trial.py ops`, xem [LAPTOP.md](LAPTOP.md).

```bash
HR_OPS_DB_PASSWORD=<mật khẩu trong HR_OPS_DB_URL> uv run hrm migrate
uv run hrm ops                              # http://localhost:8001
uv run hrm dev-token demo-vanhanh           # dán vào trang đăng nhập
```

## Triển khai trên Google Cloud

1. **Ứng dụng đăng nhập riêng** trong Entra ID, khác ứng dụng của Claude: *New registration*, redirect URI loại **Web** `https://van-hanh.congty.vn/auth/callback`,
   tạo client secret, bật *Assignment required* và chỉ gán người vận hành.
2. Lưu secret rồi chạy lại phần hạ tầng (chạy lại an toàn):
   ```bash
   read -rs S && printf %s "$S" | gcloud secrets create ops-client-secret --project $PROJECT --replication-policy user-managed --locations asia-southeast1 --data-file=-
   ./setup.sh
   ```
3. Bỏ dấu `#` ở `HR_OPS_URL`, `HR_OPS_CLIENT_ID`, `HR_OPS_GCP_PROJECT` trong `hrm.env.yaml`, chạy `./deploy.sh`, rồi nối tên miền:
   `gcloud beta run domain-mappings create --project $PROJECT --region asia-southeast1 --service hrm-ops --domain van-hanh.congty.vn`
4. Gán vai trò `OPERATOR` cho IT Admin trong Claude. Màn hình này nhận người dùng theo cùng mã định danh (`HR_IDENTITY_CLAIM`) với máy chủ MCP.

CPU, RAM của Cloud Run và CPU, RAM, ổ đĩa của Cloud SQL được đọc thẳng từ Cloud Monitoring, không phải cài gì. Số liệu chậm vài phút.
Cloud Run không có ổ đĩa riêng, và không có số liệu khi không ai dùng.

## Máy chủ khác

Agent chỉ gửi ra ngoài ba con số phần trăm mỗi phút, không mở cổng và không nhận lệnh. Mỗi máy một mã riêng: `./admin.sh agent-token may-cham-cong`.

**Windows (máy chấm công)**, từ Windows 10 hoặc Windows Server 2016, không phải cài thêm phần mềm:

1. Chép `deploy/agent/hrm_agent.ps1` sang máy đó. Máy phải ra được `https://van-hanh.congty.vn`.
2. Mở PowerShell bằng *Run as administrator* tại thư mục chứa tệp, chạy lệnh dưới rồi dán mã khi được hỏi:
   ```powershell
   powershell -ExecutionPolicy Bypass -File hrm_agent.ps1 -Install -Url https://van-hanh.congty.vn -Name may-cham-cong
   ```
3. Lệnh báo *Xong* khi số liệu đầu tiên đã tới nơi. Agent tự chạy khi máy khởi động, bằng tài khoản ít quyền LOCAL SERVICE.

Báo `401`: mã không khớp tên máy. Không kết nối được: kiểm tra tường lửa; agent không dùng proxy cài riêng cho từng người dùng.
Nhật ký: `C:\Program Files\HrmAgent\agent.log`. Gỡ: chạy lại tệp với `-Uninstall`.

**Linux**, cho chạy nền bằng systemd:

```bash
pip install psutil
HRM_AGENT_URL=https://van-hanh.congty.vn HRM_AGENT_NAME=may-ung-dung HRM_AGENT_TOKEN=<mã> python deploy/agent/hrm_agent.py
```

Máy ngừng dùng tự biến mất khỏi màn hình sau 7 ngày.
Nghi lộ mã thì đổi `HR_OPS_AGENT_KEY` rồi cấp lại mã cho mọi máy.

`admin.sh` in mã ra nhật ký Google Cloud; ai đọc được nhật ký thì gửi được số đo giả cho máy đó, không làm được gì khác.

## Một máy chủ Docker

Đặt `HR_OPS_DB_PASSWORD`, `HR_OPS_AGENT_KEY` trong `admin.env` và chạy lại `hrm migrate`. Tạo `ops.env` gồm các biến đăng nhập như `app.env`
(`HR_PUBLIC_URL`, `HR_ISSUER`, `HR_JWKS_URL`, `HR_IDENTITY_CLAIM`, `HR_ATTENDANCE_SOURCE`) và `HR_OPS_URL`, `HR_OPS_DB_URL`, `HR_OPS_CLIENT_ID`, `HR_OPS_CLIENT_SECRET`,
`HR_OPS_SESSION_KEY`, `HR_OPS_AGENT_KEY`. Sau đó: `HR_OPS_DOMAIN=van-hanh.congty.vn docker compose --profile ops up -d`. Cài agent trên chính máy chủ này để đo nó;
mã lấy bằng `docker compose run --rm admin hrm agent-token <tên máy>`.

Bản nội bộ ([INTERNAL.md](INTERNAL.md)) chưa bật được màn hình này, vì nó cần đăng nhập OIDC.
