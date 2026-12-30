# Chạy thử trên laptop

Chạy cả hệ thống trên một máy Windows, macOS hoặc Linux với **dữ liệu mẫu**, dùng Claude Desktop để trò chuyện. Không cần quyền quản trị, không cần Docker.

> Chỉ để thử. Ai ngồi trước máy cũng vào được mọi vai, nên **không nhập nhân viên, lương hay CCCD thật**.
> Nội dung Claude đọc từ hệ thống vẫn được gửi tới Anthropic như mọi cuộc trò chuyện khác.

## Cài

1. Cài [Claude Desktop](https://claude.ai/download), đăng nhập và mở một lần.
2. Cài `uv` (tự lo Python). Windows, trong PowerShell: `winget install astral-sh.uv`. macOS: `brew install uv`. Xong thì mở cửa sổ dòng lệnh mới.
3. Giải nén mã nguồn vào một thư mục cố định, đường dẫn không dấu, ví dụ `C:\hrm`. Mở dòng lệnh tại đó và chạy:
   ```
   uv run --no-dev python deploy/laptop/trial.py
   ```
4. **Thoát hẳn** Claude Desktop (biểu tượng ở khay hệ thống, chọn *Quit*) rồi mở lại.

Từ đó chỉ cần mở Claude Desktop; hệ thống tự bật khi cần. Đừng di chuyển thư mục mã nguồn; nếu di chuyển thì chạy lại bước 3.

## Dùng

Mỗi vai là một kết nối riêng trong menu công cụ của Claude. **Mỗi cuộc trò chuyện chỉ bật một vai.**

| Kết nối | Là ai |
|---|---|
| `hrm-nhan-vien` | Phạm Văn Bán, nhân viên |
| `hrm-truong-khoi` | Lê Thu Trưởng, quản lý trực tiếp của Bán |
| `hrm-gd-nhan-su` | Trần Minh Giám, giám đốc nhân sự |
| `hrm-tong-gd` | Bùi Tổng Giám, tổng giám đốc |

Thử lần lượt:

1. `hrm-nhan-vien`: "Tôi còn bao nhiêu ngày phép? Xin nghỉ phép thứ sáu tuần sau."
2. `hrm-truong-khoi`: "Tôi có việc gì cần xử lý?", rồi duyệt đơn của Bán. Hỏi thêm "Lương của Phạm Văn Bán là bao nhiêu?": hệ thống phải từ chối.
3. `hrm-gd-nhan-su`: hỏi lại câu về lương: lần này xem được.

Vai khác (chuyên viên nhân sự, chuyên viên lương, quản trị quyền...): `... trial.py setup --as nvkd hrkd cnb`. Danh sách đầy đủ: `... trial.py setup --help`.
Lệnh này thay danh sách vai đang nối, nên hãy nêu đủ các vai muốn giữ; chạy xong thì thoát hẳn và mở lại Claude Desktop.

## Lệnh khác

Thay phần cuối của lệnh ở bước 3: `trial.py ops` (màn hình vận hành), `trial.py stop` (tắt), `trial.py start` (bật lại), `trial.py remove` (gỡ hết, kể cả dữ liệu thử).
Đã dùng phần đăng nhập bên dưới thì chạy `login_trial.py stop` trước khi `remove`: `remove` xoá cả dữ liệu của phần đó nhưng không tắt nó.

## Thử đăng nhập bằng tên và mật khẩu

Bản này tách riêng (database, cổng, khoá ký riêng) nhưng dùng chung PostgreSQL, nên cần chạy `trial.py` ở trên trước. Tiện ích ở bước 3 chỉ cài được trên Windows. Thay phần cuối của lệnh ở bước 3:

1. `login_trial.py`: tạo và bật. Máy khởi động lại thì chạy lại lệnh này.
2. `login_trial.py password nvkd`: in mật khẩu tạm cho một người mẫu; trang đăng nhập sẽ yêu cầu đổi.
3. `login_trial.py pack`: tạo `dist/hrm-thu-may-nay.mcpb`. Claude Desktop → *Settings* → *Extensions* → *Advanced settings* → *Install Extension*, chọn tệp này.
4. Nói với Claude: *"Đăng nhập hệ thống nhân sự"*. Tiện ích dùng năm tool `hrm_login`, `hrm_logout`, `hrm_tools`, `hrm_read`, `hrm_write`; giữ `hrm_write` ở chế độ luôn hỏi.
5. `login_trial.py stop`: tắt trang đăng nhập và máy chủ MCP của phần này. Gỡ tiện ích trong *Settings* → *Extensions*.

`http` chỉ được chấp nhận với `localhost`; triển khai thật vẫn bắt buộc `https`, xem [INTERNAL.md](INTERNAL.md).

## Khi có lỗi

- **Không tải được gói hoặc báo lỗi chứng chỉ** (mạng công ty): đặt `UV_SYSTEM_CERTS=1` rồi chạy lại; cần ra được `pypi.org`, `github.com` và `repo1.maven.org`.
- **Windows thiếu `vcruntime140.dll`, `msvcp140.dll`**: `winget install Microsoft.VCRedist.2015+.x64`.
- **Claude không thấy kết nối**: chưa thoát hẳn Claude, hoặc công ty chặn máy chủ MCP cục bộ trong Claude Desktop.
- Nhật ký: `%LOCALAPPDATA%\hrm-thu-nghiem` (Windows), `~/Library/Application Support/hrm-thu-nghiem` (macOS), `~/.local/share/hrm-thu-nghiem` (Linux).
