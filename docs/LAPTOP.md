# Chạy thử trên laptop

Chạy cả hệ thống trên một máy Windows với **dữ liệu mẫu**, dùng Claude Desktop để trò chuyện. Không cần quyền quản trị, không cần Docker.

Claude Desktop **bắt buộc** nối qua tiện ích (extension) HRM: mỗi người đăng nhập bằng tên và mật khẩu của mình trên trang web của hệ thống. Không khai báo kết nối HRM bằng tay trong tệp cấu hình của Claude.

> Chỉ để thử. Ai dùng được máy này đều tự cấp được mật khẩu cho mọi vai, nên **không nhập nhân viên, lương hay CCCD thật**.
> Nội dung Claude đọc từ hệ thống vẫn được gửi tới Anthropic như mọi cuộc trò chuyện khác.

## Cài

1. Cài [Claude Desktop](https://claude.ai/download), đăng nhập và mở một lần.
2. Cài `uv` (tự lo Python), trong PowerShell: `winget install --id astral-sh.uv --exact --source winget`. Xong thì mở cửa sổ dòng lệnh mới.
3. Đặt mã nguồn vào một thư mục cố định, đường dẫn ngắn và không dấu, ví dụ `C:\hrm`. Mở dòng lệnh tại đó và chạy:
   ```
   uv run --no-dev python deploy/laptop/trial.py
   ```
   Lệnh này cài và bật hệ thống, rồi tạo tiện ích `dist\hrm-thu-may-nay.mcpb`.
4. Cài tiện ích: Claude Desktop → *Settings* → *Extensions* → *Advanced settings* → *Install Extension*, chọn tệp vừa tạo. Giữ nguyên hai địa chỉ điền sẵn.

## Đăng nhập

1. Lấy mật khẩu tạm cho một người mẫu, ví dụ `nvkd`:
   ```
   uv run --no-dev python deploy/laptop/trial.py password nvkd
   ```
   Mật khẩu dùng được trong 72 giờ.
2. Nói với Claude: *"Đăng nhập hệ thống nhân sự"*. Nhập tên và mật khẩu trên trang web vừa mở; lần đầu trang sẽ yêu cầu đổi mật khẩu. **Không dán mật khẩu vào cuộc trò chuyện.**
3. Khi Claude hỏi quyền, giữ `hrm_write` ở chế độ luôn hỏi: tool này ghi và duyệt dữ liệu.

Đổi người: nói lại câu trên, phiên cũ tự kết thúc. Thoát hẳn Claude Desktop thì phải đăng nhập lại.

| Tên đăng nhập | Là ai |
|---|---|
| `nvkd` | Phạm Văn Bán, nhân viên kinh doanh |
| `truongkd` | Lê Thu Trưởng, quản lý trực tiếp của Bán |
| `giamdoc` | Trần Minh Giám, giám đốc nhân sự |
| `tonggd` | Bùi Tổng Giám, tổng giám đốc |
| `hrkd` | Đỗ Thị Nhân, chuyên viên nhân sự |
| `cnb` | Ngô Văn Lương, chuyên viên lương |
| `nvkd2`, `nvit` | Hoàng Thị Hàng, nhân viên kinh doanh; Vũ Quốc Mã, kỹ sư phần mềm |
| `quyen1`, `quyen2` | Quản trị quyền; duyệt quyền |
| `kiemtoan` | Kiểm toán |

## Thử lần lượt

1. Đăng nhập `nvkd`: "Tôi còn bao nhiêu ngày phép? Xin nghỉ phép thứ sáu tuần sau."
2. Đăng nhập `truongkd`: "Tôi có việc gì cần xử lý?", rồi duyệt đơn của Bán. Hỏi thêm "Lương của Phạm Văn Bán là bao nhiêu?": hệ thống phải từ chối.
3. Đăng nhập `giamdoc`: hỏi lại câu về lương: lần này xem được.

## Lệnh khác

Thay phần cuối của lệnh ở bước cài:

| Lệnh | Việc |
|---|---|
| `trial.py start` | Bật lại. **Cần chạy sau mỗi lần khởi động máy** |
| `trial.py stop` | Tắt |
| `trial.py pack` | Chỉ đóng gói lại tiện ích |
| `trial.py ops` | Mở màn hình vận hành |
| `trial.py remove` | Gỡ hết, kể cả dữ liệu thử. Gỡ tiện ích riêng trong *Settings* → *Extensions* |

`http` chỉ được chấp nhận với chính máy này; triển khai thật vẫn bắt buộc `https`, xem [INTERNAL.md](INTERNAL.md).

## Nâng từ bản cũ

Bản cũ thêm các kết nối `hrm-nhan-vien`, `hrm-truong-khoi`... thẳng vào Claude Desktop, không cần đăng nhập. Cách đó đã bỏ. Chạy lại lệnh ở bước cài: script tự gỡ các kết nối đó, rồi thoát hẳn Claude Desktop (biểu tượng ở khay hệ thống, chọn *Quit*) và mở lại.
Dữ liệu từng nhập qua các kết nối đó nằm ở database riêng và không chuyển sang.

## Khi có lỗi

- **Claude báo máy chủ không trả lời**: hệ thống chưa bật, chạy `trial.py start`.
- **Không thấy tiện ích hoặc không cài được**: công ty có thể chặn tiện ích trong Claude Desktop; hỏi IT.
- **Không tải được gói hoặc báo lỗi chứng chỉ** (mạng công ty): đặt `UV_SYSTEM_CERTS=1` rồi chạy lại; cần ra được `pypi.org`, `github.com` và `repo1.maven.org`.
- **Thiếu `vcruntime140.dll`, `msvcp140.dll`**: `winget install Microsoft.VCRedist.2015+.x64`.
- Nhật ký: `%LOCALAPPDATA%\hrm-thu-nghiem` và thư mục con `dang-nhap`.
