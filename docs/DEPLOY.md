# Triển khai trên Google Cloud, đăng nhập Microsoft 365

```
Claude ── HTTPS ──> Cloud Run (máy chủ MCP) ──> Cloud SQL (PostgreSQL 16)
   └─ đăng nhập ──> Microsoft Entra ID              ▲
Cloud Scheduler ──> Cloud Run job (ETL) ────────────┘
                         └── VPN ──> database chấm công của công ty (chỉ đọc)
```

Ở cách triển khai này hệ thống không giữ mật khẩu nhân viên. Vùng mặc định là Singapore (`asia-southeast1`).

## Cần chuẩn bị

| Ai | Việc |
|---|---|
| Quản trị Google Cloud | Dự án có bật thanh toán, quyền Owner lúc cài |
| Quản trị Microsoft 365 | Quyền tạo App registration (bước 1) |
| Quản trị tên miền | Một tên miền con, ví dụ `hr.congty.vn`. Tên miền gốc phải là tên miền đã xác minh trong Microsoft 365 |
| Quản trị chấm công | Tài khoản database **chỉ đọc**, và đường VPN từ công ty tới Google Cloud nếu database nằm trong mạng nội bộ |
| Pháp chế | Xem mục *Dữ liệu cá nhân* cuối trang |

## 1. Microsoft Entra ID

1. *App registrations* → *New registration*: một tenant; Redirect URI loại **Web**: `https://claude.ai/api/mcp/auth_callback`.
2. *Manifest*: `requestedAccessTokenVersion` = `2`. Làm bước này trước bước 3.
3. *Expose an API*: Application ID URI = `https://hr.congty.vn/mcp`, **đúng từng ký tự** như `HR_PUBLIC_URL`. Thêm scope tên `access`.
4. *Certificates & secrets*: tạo client secret; ghi lại hạn dùng, hết hạn thì mọi người không đăng nhập được.
5. *Enterprise applications* → ứng dụng này → *Properties* → *Assignment required* = Yes, rồi gán nhóm dùng thử.

Ghi lại **Tenant ID**, **Client ID**, và **Object ID** của hai người sẽ quản trị quyền.

## 2. Cài đặt

Chạy trong Cloud Shell, tại thư mục `deploy/gcp`:

```bash
export PROJECT=ma-du-an
./setup.sh                                        # hạ tầng: database, bí mật, tài khoản dịch vụ
cp hrm.env.example.yaml hrm.env.yaml              # điền tên miền, TENANT_ID, CLIENT_ID
./deploy.sh                                       # dựng ảnh, tạo bảng, đưa lên

./admin.sh bootstrap-user an   --external-id <Object ID của An>   --name "An"   --role ACCESS_ADMIN
./admin.sh bootstrap-user binh --external-id <Object ID của Bình> --name "Bình" --role ACCESS_APPROVER
gcloud beta run domain-mappings create --project $PROJECT --region asia-southeast1 --service hrm --domain hr.congty.vn
./admin.sh check                                  # không được còn dòng LỖI
```

Lệnh `domain-mappings` in ra bản ghi DNS cần tạo; chứng chỉ HTTPS có sau khi DNS trỏ đúng. `check` chạy bằng tài khoản quản trị nên luôn có một
cảnh báo về `HR_DB_ADMIN_URL`; máy chủ MCP không có biến này. Không chạy `seed-demo` trên database thật.

`hrm migrate` (nằm trong `deploy.sh`) luôn tạo sẵn tài khoản `system` với vai trò `SYSTEM_ADMIN`. Tài khoản này chưa gắn với ai nên chưa ai vào được; với hai lệnh `bootstrap-user` ở trên
thì không cần dùng tới. Muốn dùng nó để tạo hai người quản trị quyền ngay trong Claude, xem *Vai trò có sẵn* trong [README](../README.md).

Nếu tổ chức chặn `--allow-unauthenticated` (chính sách *Domain restricted sharing*), quản trị Google Cloud cần cho phép riêng dự án này. Claude không có
tài khoản Google, và máy chủ MCP tự kiểm token Microsoft ở mọi lời gọi.

### Đưa dữ liệu ban đầu vào

Làm qua Claude sau khi đã kết nối (bước 3), theo đúng thứ tự:

1. An đề nghị tạo tài khoản cho giám đốc nhân sự, tổng giám đốc, chuyên viên lương, nhân viên nhân sự (`access_user_create_propose`) và gán vai trò; Bình duyệt.
   `HR_STAFF` gán theo đơn vị nên làm sau bước 2.
2. Giám đốc nhân sự tạo cây đơn vị (`org_unit_save`), đơn vị gốc trước.
3. Nhân viên nhân sự nhập [file hồ sơ](mau-nhap-lieu/mau-ho-so-nhan-vien.xlsx); giám đốc nhân sự duyệt.
4. An gắn các tài khoản ở bước 1 với hồ sơ (`access_user_link_propose`), tạo tài khoản cho những người còn lại; Bình duyệt.
5. Chuyên viên lương nhập [file lương](mau-nhap-lieu/mau-luong.xlsx); giám đốc nhân sự review, tổng giám đốc duyệt.
6. Trình riêng lương giám đốc nhân sự và tổng giám đốc. Lương tổng giám đốc cần người thứ hai duyệt, ví dụ chủ tịch: tạo vai trò có `employee.read`,
   `compensation.read`, `compensation.approve` phạm vi COMPANY bằng `role_save_propose`. Thiếu lương của một người thì bảng lương không trình được.

## 3. Kết nối Claude

Thêm connector tuỳ chỉnh: URL `https://hr.congty.vn/mcp`, nhập Client ID và client secret ở bước 1. Đặt các tool trình, review, duyệt và trả tiền ở chế độ luôn hỏi.
Chỉ nên cho phép tự động các tool chỉ đọc. Người chưa được cấp quyền chỉ thấy `whoami`, tool này báo mã định danh để gửi quản trị quyền.

**Đăng nhập báo `AADSTS9010010`:** lỗi đã biết giữa Claude và Entra ID, xảy ra khi tham số `resource` không khớp Application ID URI.

1. Kiểm lại bước 1.2, 1.3 và `HR_SCOPES`: tên scope phải đầy đủ, có cả địa chỉ.
2. Vẫn lỗi thì bật `HR_ENTRA_BRIDGE: "true"`, chạy lại `deploy.sh`, xoá và thêm lại connector. Máy chủ MCP sẽ đứng giữa bước đăng nhập để bỏ tham số này;
   mọi người vẫn đăng nhập ở trang Microsoft và token vẫn do Microsoft ký. Client secret khi đó đi qua máy chủ, nhưng không được lưu hay ghi nhật ký.

**Đăng nhập được nhưng bị từ chối (401):** nhật ký Cloud Run ghi `Từ chối token: InvalidAudienceError` (sai `HR_AUDIENCE`) hoặc `InvalidIssuerError` (sai `HR_ISSUER`, thường do quên bước 1.2).
`Từ chối token: thiếu scope ...`: scope trong `HR_SCOPES` không khớp tên ở bước 1.3. Máy chủ chỉ nhận access token có đủ scope này; ID token bị từ chối.
Muốn biết chính xác một token bị từ chối vì sao: `hrm check --token-stdin`, dán token vào stdin.

**Nhà cung cấp đăng nhập khác** (Okta, Keycloak...): dùng được nếu phát hành access token dạng JWT ký RS256, PS256 hoặc ES256, có `exp`, `iss`, `aud`, hỗ trợ PKCE S256.
Đặt `HR_ISSUER`, `HR_JWKS_URL`, `HR_AUDIENCE`, `HR_SCOPES`, và `HR_IDENTITY_CLAIM` là mã người dùng không đổi (thường là `sub`; không dùng email). Nhà cung cấp phát hành token không phải JWT,
như Google, cần một lớp trung gian như Keycloak: Keycloak nối với Google để đăng nhập, còn hệ thống này chỉ nhận token của Keycloak.

## 4. Database chấm công

Hỗ trợ SQL Server, MySQL và PostgreSQL.

1. Tạo tài khoản chỉ có quyền `SELECT` trên các bảng cần đọc.
2. Lưu địa chỉ vào Secret Manager. Ký tự đặc biệt trong mật khẩu phải mã hoá kiểu URL (`@` thành `%40`):
   ```bash
   read -rs URL    # mssql://hrm_doc:MAT_KHAU@10.0.0.5:1433/TenDatabase
   printf %s "$URL" | gcloud secrets create attendance-db-url --project $PROJECT --replication-policy user-managed --locations asia-southeast1 --data-file=-
   ./setup.sh     # cấp quyền đọc bí mật vừa tạo
   ```
   Kết nối **bắt buộc mã hoá và kiểm chứng chỉ** (`HR_ATTENDANCE_TLS`, mặc định `verify`), nên địa chỉ phải dùng đúng tên máy ghi trong chứng chỉ, không dùng IP nếu
   chứng chỉ không có IP đó. Máy chủ dùng chứng chỉ do CA nội bộ cấp (hoặc tự ký) thì lưu chứng chỉ đó rồi đặt `HR_ATTENDANCE_CA_FILE: "/secrets/attendance-ca.pem"`:
   ```bash
   gcloud secrets create attendance-ca --project $PROJECT --replication-policy user-managed --locations asia-southeast1 --data-file=ca.pem
   ./setup.sh
   ```
   Tạm thời chưa cài được chứng chỉ: `encrypt` có mã hoá nhưng không chống được máy giả mạo; `off` không bắt buộc mã hoá, `hrm check` sẽ báo LỖI.
3. Trong `hrm.env.yaml`, đặt `HR_ATTENDANCE_SOURCE` và `HR_ATTENDANCE_QUERY`. Câu lệnh trả về:
   - `ref`: khoá duy nhất và không đổi của mỗi lần chấm;
   - `badge`: **mã nhân viên trong hệ thống này**, lấy từ bảng map của máy chấm công;
   - `at`: giờ chấm, theo giờ Việt Nam.

   Mẫu cho SQL Server; thay tên bảng, tên cột theo database thật:
   ```sql
   SELECT c.ID AS ref, COALESCE(CAST(m.MA_NV AS varchar(50)), CONCAT('MAY-', c.USERID)) AS badge, c.GIO_CHAM AS at
   FROM BANG_CHAM c LEFT JOIN BANG_MAP m ON m.USERID = c.USERID
   WHERE c.GIO_CHAM >= %(start)s AND c.GIO_CHAM < %(end)s
   ```
   - Dùng `LEFT JOIN` và `COALESCE` như trên: id chưa có trong bảng map sẽ hiện thành `MAY-<id>` ở mục mã không khớp. Dùng `JOIN` thường thì lần chấm
     của người đó biến mất và họ bị tính vắng mà không có cảnh báo.
   - Mỗi máy đánh id riêng (id 5 ở hai máy là hai người) thì phải nối thêm theo mã máy.
   - Một người có nhiều id thì vẫn đúng. Một id gắn với nhiều mã thì lần chấm **không** được ghi cho ai, và hiện ở mục mã không khớp với chữ `TRÙNG MAP`.
   - Sửa bảng map xong thì đồng bộ lại các ngày bị thiếu bằng `attendance_sync_run`.
4. Tạo tài khoản máy cho ETL: `./admin.sh bootstrap-user svc-etl --external-id svc-etl --name "ETL chấm công" --role ETL_SERVICE`
5. `NETWORK=... SUBNET=... ./deploy.sh`, rồi `./admin.sh check` để xem đọc được bao nhiêu lần chấm của ngày hôm qua.

ETL chạy mỗi giờ từ 8:10 đến 22:10, mỗi lần đọc lại 3 ngày. Ngày làm việc mà nguồn không có dòng nào thì **không** ghi nhận, để không ai bị tính vắng oan khi máy hỏng;
lần chạy đó báo lỗi trong Cloud Scheduler/Cloud Run. Nên đặt cảnh báo email cho job lỗi. Máy hỏng quá 3 ngày thì chạy lại bằng `attendance_sync_run` trong Claude.

## 5. Vận hành

- **Cập nhật:** `git pull && ./deploy.sh`. Ảnh Docker gốc được ghim theo mã băm nên không tự đổi; Dependabot mở pull request khi có bản vá, cần duyệt đều. Database được nâng cấp trước, máy chủ mới lên sau.
- **Sao lưu:** hằng ngày, giữ 30 bản, và khôi phục được về một thời điểm bất kỳ trong các ngày gần đây. Thử khôi phục một lần trước khi có dữ liệu thật.
- **Quyền Google Cloud:** ai đọc được bí mật `hr-db-url` hoặc `hr-db-admin-url` thì vượt được phân quyền. Giữ số người có quyền Owner ở mức tối thiểu.
- **Giới hạn tần suất:** mỗi người tối đa 120 lần gọi tool một phút và 1000 lần một giờ (`HR_USER_PER_MINUTE`, `HR_USER_PER_HOUR`); vượt thì bị từ chối và ghi nhật ký.
  Có thêm giới hạn theo địa chỉ IP: 1200 lần một phút ở điểm MCP (`HR_IP_PER_MINUTE`; người dùng claude.ai đi chung dải IP nên để rộng), 120 lần ở các đường không cần đăng nhập
  (`HR_LOGIN_PER_MINUTE`). Đếm riêng ở từng bản Cloud Run (tối đa 3), nên mức thực tế có thể gấp 3. Có thêm bộ cân bằng tải phía trước thì đặt `HR_PROXY_HOPS` bằng số proxy.
  Chống tấn công từ chối dịch vụ quy mô lớn cần thêm Cloud Armor; phần này chỉ chặn ở mức ứng dụng.

## Dữ liệu cá nhân

Không phải tư vấn pháp lý; pháp chế cần xác nhận:

- Google Cloud chưa thấy công bố vùng tại Việt Nam, nên dữ liệu lưu ở Singapore. Điểm b khoản 6 Điều 20 Luật Bảo vệ dữ liệu cá nhân 2025 miễn hồ sơ đánh giá tác động
  chuyển dữ liệu xuyên biên giới khi công ty lưu dữ liệu **của người lao động mình** trên dịch vụ đám mây. Các nghĩa vụ bảo vệ dữ liệu khác vẫn áp dụng.
- **Thời hạn lưu:** đề nghị sửa định danh, đổi lương, người phụ thuộc và danh sách nhập hàng loạt giữ một bản sao của CCCD, tài khoản, lương. Nhân sự và pháp chế
  quyết định số ngày rồi đặt `HR_RETENTION_DAYS` (tối thiểu 30). `hrm purge` chỉ đếm; `hrm purge --apply` xoá giá trị, **không hoàn tác được**, giữ lại ai đề nghị,
  ai duyệt, khi nào. Trên Google Cloud, `deploy.sh` đặt lịch xoá mỗi đêm khi có biến này; nên chạy `./admin.sh purge` xem trước. Máy chủ Docker: tự đặt cron,
  xem mục cuối trang. Hồ sơ hiện tại, lịch sử lương, bảng lương và nhật ký không bị đụng tới; bản sao lưu cũ vẫn còn dữ liệu tới khi hết hạn.
- Miễn trừ trên có gồm việc dữ liệu đi qua **Claude** hay không là câu hỏi riêng. Người phụ thuộc cũng không phải người lao động của công ty.

## Dùng thử

1. Nhóm 5–10 người: một phòng, quản lý của họ, nhân sự, lương, tổng giám đốc và hai quản trị quyền.
2. Tuần đầu dùng hồ sơ, nghỉ phép, giải trình. Kiểm mỗi vai trò không xem được thứ ngoài phạm vi.
3. Chạy bảng lương song song với cách làm hiện tại ít nhất một kỳ và đối chiếu từng người trước khi dùng để trả tiền.

## Cách khác: một máy chủ Linux có Docker

`deploy/compose.yml` chạy Caddy (HTTPS tự động), máy chủ MCP và PostgreSQL trên một máy. Cấu hình giống trên nhưng đặt trong `app.env`; tự lo sao lưu.

```bash
cd deploy
cp app.env.example app.env && cp admin.env.example admin.env      # mật khẩu ngẫu nhiên, chỉ gồm chữ và số
printf %s 'MAT_KHAU_QUAN_TRI' > db_admin.secret && chmod 600 *.env *.secret
export HR_DOMAIN=hr.congty.vn
docker compose build && docker compose --profile db up -d db
docker compose run --rm admin hrm migrate                         # rồi bootstrap-user như trên
docker compose run --rm app hrm check && docker compose up -d
```

Chấm công và xoá dữ liệu quá hạn không có lịch sẵn ở cách này; đặt cron trên máy chủ (giờ của máy là giờ Việt Nam).
Ghi `HR_DOMAIN=hr.congty.vn` vào `deploy/.env` để lệnh chạy từ cron cũng có biến này, và tạo tài khoản `svc-etl` như mục 4:

```
10 8-22 * * * cd /duong-dan/deploy && docker compose run --rm -T app hrm etl-attendance
40 2 * * * cd /duong-dan/deploy && docker compose run --rm -T admin hrm purge --apply
```

Dòng thứ hai chỉ đặt khi đã có `HR_RETENTION_DAYS` trong `app.env`.

Màn hình vận hành: xem [OPERATIONS.md](OPERATIONS.md), mục *Một máy chủ Docker*.
Chạy trong mạng nội bộ, không mở ra internet: xem [INTERNAL.md](INTERNAL.md).
