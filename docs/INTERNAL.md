# Bản thử nghiệm: chạy trong mạng nội bộ, đăng nhập bằng tên và mật khẩu

```
Máy người dùng                                          Mạng nội bộ
Claude Desktop ─stdio─ Tiện ích HRM ─── token ────────▶ máy chủ MCP ─▶ PostgreSQL
                            ▲ mã một lần                     ▲
Trình duyệt ── tên, mật khẩu ─▶ trang đăng nhập HRM ─────────┘ (tài khoản HRM: bản băm trong database)
                                     └── LDAPS ─▶ Active Directory (tài khoản Windows)
```

1. Người dùng nói với Claude *"đăng nhập hệ thống nhân sự"*. Claude gọi `hrm_login`, trình duyệt mở trang đăng nhập.
2. Người dùng chọn loại tài khoản, nhập tên và mật khẩu.
3. Đúng thì token tự về tiện ích, không phải chép tay. Claude dùng được các chức năng theo quyền của người đó, ngay trong cuộc trò chuyện đang mở.

**Mật khẩu không đi qua Claude.** Nhưng câu hỏi và kết quả tool vẫn được gửi tới Anthropic như mọi cuộc trò chuyện Claude, và máy người dùng vẫn cần ra internet để dùng Claude.
Máy chủ HRM không mở cổng nào ra internet. **Chỉ dùng với dữ liệu mẫu** cho tới khi xong mục *Chưa có* cuối trang.

## Hai loại tài khoản

| | Tài khoản Windows (AD) | Tài khoản riêng của HRM |
|---|---|---|
| Bật bằng | `HR_AUTH_LDAP_URL` | `HR_AUTH_LOCAL=true` |
| Mã định danh (`external_id`) | SID, xem bằng `whoami /user` | `local:<tên đăng nhập>` |
| Ai kiểm mật khẩu | Active Directory; HRM không lưu | HRM, chỉ lưu bản băm scrypt |
| Cấp, đặt lại mật khẩu | Như Windows | IT chạy `hrm set-password`, mật khẩu tạm 72 giờ, phải đổi khi đăng nhập |
| Khi nghỉ việc | Khoá AD là đủ, có hiệu lực trong 10 phút | Phải khoá tài khoản trong HRM |

Bật một loại thì trang không hỏi loại tài khoản. Nên ưu tiên tài khoản Windows, chỉ cấp tài khoản HRM cho người không có tài khoản AD.

## 1. Chuẩn bị

- **DNS:** `hrm.nor.local` và `hrm-login.nor.local` cùng trỏ tới máy chủ Linux. Thay `nor.local` bằng tên thật (`echo %USERDNSDOMAIN%`).
- **Chứng chỉ** từ CA nội bộ cho cả hai tên, cùng tệp chứng chỉ của CA (PEM). Danh sách thu hồi (CRL) của CA phải đọc được từ máy người dùng.
- **Chỉ khi dùng tài khoản Windows:** một tài khoản AD thường, chỉ đọc (`svc-hrm-ldap`), và domain controller có LDAPS. Không cần keytab hay SPN.

## 2. Máy chủ (Linux có Docker)

```bash
cd deploy/internal
cp env.example .env && cp app.env.example app.env && cp login.env.example login.env && cp admin.env.example admin.env
mkdir -p certs secrets
```

Điền các tệp `.env` (mật khẩu database chỉ gồm chữ và số), rồi đặt:

| Tệp | Nội dung |
|---|---|
| `certs/hrm.crt`, `certs/hrm.key` | Chứng chỉ cho hai tên miền |
| `secrets/token.pem` | Khoá ký token: `openssl genrsa -out secrets/token.pem 3072`. Ai có tệp này thì giả được mọi người dùng |
| `secrets/ca.pem` | Chứng chỉ của CA nội bộ, để tin domain controller |
| `db_admin.secret` | Mật khẩu quản trị database, giống trong `admin.env` |

```bash
chmod 600 *.env .env *.secret
docker compose build
sudo chown -R "$(docker run --rm hrm-mcp id -u)" secrets && sudo chmod 500 secrets && sudo sh -c 'chmod 400 secrets/*'
docker compose up -d db
docker compose run --rm admin hrm migrate
docker compose run --rm admin hrm seed-demo
docker compose up -d
```

Cấp mật khẩu cho tài khoản `system` (vai trò `SYSTEM_ADMIN`, được `hrm migrate` tạo sẵn; cần `HR_AUTH_LOCAL=true`):

```bash
docker compose run --rm admin hrm set-password system
```

Đăng nhập bằng tài khoản này, nhờ Claude tạo người dùng và gán `ACCESS_ADMIN`, `ACCESS_APPROVER`, `AUDITOR`, `ETL_SERVICE` hoặc `OPERATOR`; có hiệu lực ngay, không cần duyệt.
Vai trò nghiệp vụ vẫn cần đề nghị và duyệt. Tài khoản `local:` mới tạo còn cần `hrm set-password <tên>`.

Gắn tài khoản mẫu với người thử. Tài khoản Windows:

```bash
docker compose run --rm admin hrm bootstrap-user nvkd --external-id S-1-5-21-... --name "Phạm Văn Bán" --role EMPLOYEE
```

Tài khoản riêng của HRM, rồi cấp mật khẩu tạm:

```bash
docker compose run --rm admin hrm bootstrap-user truongkd --external-id local:truongkd --name "Lê Thu Trưởng" --role EMPLOYEE
```

```bash
docker compose run --rm admin hrm set-password truongkd
```

Đưa mật khẩu tạm trực tiếp cho người dùng, không gửi qua Claude. Người quên mật khẩu HRM cũng dùng lệnh này; nó đóng luôn các phiên đang mở của người đó.
Khi dùng thật, tạo tài khoản bằng `access_user_create_propose` để có người duyệt.

## 3. Tiện ích cho Claude Desktop

Sửa hai địa chỉ mặc định trong `deploy/windows/extension/manifest.json`, rồi đóng gói (cần Node, trên máy bất kỳ):

```bash
npx @anthropic-ai/mcpb pack deploy/windows/extension hrm-noi-bo.mcpb
```

Trên máy thử: Claude Desktop → *Settings* → *Extensions* → *Advanced settings* → *Install Extension*, chọn `hrm-noi-bo.mcpb`. Nói với Claude: *"Đăng nhập hệ thống nhân sự"*.
Tiện ích chạy trên Windows 10 (bản 1803) trở lên, vì dùng `curl.exe` và kho chứng chỉ của Windows. Triển khai nhiều máy: Owner của Claude Team/Enterprise tải tệp này lên danh sách tiện ích của tổ chức.

Tiện ích có năm tool riêng. Trừ `hrm_logout`, các tool này có sẵn từ trước khi đăng nhập, nên dùng được cả ở ứng dụng không tải lại danh sách tool sau khi đăng nhập:

| Tool | Việc |
|---|---|
| `hrm_login`, `hrm_logout` | Mở trang đăng nhập (cũng dùng để đổi người); kết thúc phiên |
| `hrm_tools` | Xem các chức năng người đang đăng nhập được dùng, và tham số của từng chức năng |
| `hrm_read` | Chạy một chức năng chỉ đọc |
| `hrm_write` | Chạy một chức năng ghi, trình hoặc duyệt |

**Đừng cho phép tự động `hrm_write`**: nó chạy được mọi chức năng ghi, gồm cả duyệt lương và cấp quyền. `hrm_read` từ chối các chức năng ghi. Quyền vẫn do máy chủ kiểm ở mỗi lần gọi.

## 4. Khi có lỗi

| Hiện tượng | Nguyên nhân thường gặp |
|---|---|
| Trang đăng nhập không mở | Mạng, VPN, DNS, hoặc máy không tin CA nội bộ. Mở `https://hrm-login.nor.local/login` trong trình duyệt: hiện "Mở từ Claude" là thông |
| "Hệ thống chưa kiểm được tài khoản" | Không nối được AD hoặc database; xem `docker compose logs login` |
| "Mã đăng nhập đã hết hạn", hoặc trình duyệt không mở được `127.0.0.1` | Để trang đăng nhập quá 5 phút, hoặc mã đã dùng; nhờ Claude đăng nhập lại |
| "Sai quá nhiều lần" | Quá 4 lần trong 15 phút; chờ hết 15 phút |
| "Mật khẩu Windows đã hết hạn" | Đổi mật khẩu trên máy Windows |
| Đăng nhập được nhưng `hrm_tools` chỉ có `whoami` | Mã định danh chưa có tài khoản, hoặc tài khoản bị khoá; `whoami` báo mã để gửi quản trị quyền |

## Bảo mật

- Token sống 10 phút, tự gia hạn trong một phiên tối đa 8 giờ (`HR_AUTH_SESSION_HOURS`), chỉ nằm trong bộ nhớ của tiện ích. Thoát Claude Desktop là phải đăng nhập lại.
- Mã đăng nhập dùng một lần, trong 1 phút, gắn với đúng tiện ích đã mở trang (PKCE) và chỉ trả về chính máy đang mở trang.
- Khoá phiên đổi ở mỗi lần gia hạn; khoá cũ bị dùng lại thì huỷ cả phiên. Database chỉ lưu bản băm.
- Sai 4 lần trong 15 phút thì chặn tên đó. Nếu AD khoá tài khoản sau 5 lần sai trong thời gian dài hơn 15 phút, người khác vẫn có thể cố tình làm khoá tài khoản AD qua trang này.
- Đăng nhập đúng, sai và đổi mật khẩu đều vào nhật ký; mật khẩu thì không.
- Trang đăng nhập nối database bằng role `hr_auth`, chỉ gọi được các hàm `hr.auth_*`, không đọc được hồ sơ nhân sự.
- Nhóm AD **không** tạo ra quyền. Quyền vẫn do vai trò trong hệ thống, đề nghị và duyệt bởi hai người, trừ các vai trò do `SYSTEM_ADMIN` gán thẳng.
- Người giữ tài khoản `system` tạo được cả người đề nghị lẫn người duyệt quyền, nên có thể một mình đi vòng quy tắc hai người. Dựng xong thì nên khoá tài khoản này.

## Chưa có

- **Chấm công:** các tệp mẫu chưa đặt `HR_ATTENDANCE_SOURCE` và chưa có lịch chạy, nên chưa tính được công và bảng lương; cấu hình như [DEPLOY.md](DEPLOY.md), mục 4.
- **Nhập lại mật khẩu khi duyệt.** Trong lúc phiên còn mở, Claude gọi được cả tool duyệt. Phải xong phần này trước khi dùng cho lương, quyền và quyết toán thật.
- Đăng nhập hai lớp (OTP). Lộ mật khẩu là vào được, nếu ở trong mạng công ty.
- Người quản trị máy chủ đặt lại được mật khẩu HRM của bất kỳ ai; việc này có ghi nhật ký nhưng chưa cần người thứ hai duyệt.
- Màn hình vận hành vẫn cần đăng nhập OIDC, nên chưa bật ở bản này.
- `hrm check` chưa biết cấu hình nội bộ: sẽ báo LỖI với `HR_JWKS_URL` dạng http trong mạng Docker.
- Sao lưu, máy chủ dự phòng, đẩy nhật ký ra nơi khác.
