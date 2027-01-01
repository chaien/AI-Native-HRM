# Agent-first-hrm

Hệ thống quản trị nhân sự không có giao diện nghiệp vụ riêng: người dùng trò chuyện với Claude, Claude gọi hệ thống qua MCP.
Có hai trang web phụ, đều tách khỏi MCP: [màn hình vận hành](docs/OPERATIONS.md) chỉ xem, cho người trực hệ thống; và
[trang đăng nhập](docs/INTERNAL.md), chỉ dùng khi chạy trong mạng nội bộ, thay cho nhà cung cấp đăng nhập (IdP) như Microsoft 365.

```
Người dùng ─ Claude ──(MCP/HTTP + OAuth access token)──┐
┌──────────────────────────────────────────────────────▼─────────────┐
│ MCP        src/hrm/mcp_layer   xác thực token, danh mục tool,       │
│                                lọc tool theo quyền, ghi nhật ký     │
│ Nghiệp vụ  src/hrm/domain      quy tắc nhân sự, quy trình hai người │
│ Lưu trữ    src/hrm/storage     PostgreSQL, Row-Level Security       │
└───────────────────────────────▲─────────────────────────────────────┘
                                │ role hr_ops: chỉ gọi được hàm hr.ops_*
Người vận hành ─ trình duyệt ─ src/hrm/ops (trang web + lớp logic riêng, chỉ xem)
```

| Tài liệu | Dành cho |
|---|---|
| [Hướng dẫn sử dụng](docs/huong-dan-su-dung.html) | Người dùng, theo từng vai trò (mở bằng trình duyệt) |
| [LAPTOP.md](docs/LAPTOP.md) | Người muốn thử trên máy của mình với dữ liệu mẫu |
| [DEPLOY.md](docs/DEPLOY.md) | Triển khai trên Google Cloud, đăng nhập Microsoft 365 |
| [INTERNAL.md](docs/INTERNAL.md) | Bản thử nghiệm trong mạng nội bộ, đăng nhập bằng tên và mật khẩu qua tiện ích Claude Desktop |
| [OPERATIONS.md](docs/OPERATIONS.md) | IT Admin: màn hình vận hành và agent đo máy chủ |
| [ROADMAP.md](docs/ROADMAP.md) | Trạng thái từng chặng và các quy tắc đã chốt |

Kịch bản kiểm thử vòng đời một nhân viên, đủ các vai trò trừ `SYSTEM_ADMIN` (kiểm riêng ở `tests/test_system_admin.py`), kèm kết quả: [docs/kich-ban-vong-doi.html](docs/kich-ban-vong-doi.html).
Chạy lại: `uv run python tests/lifecycle/run.py --html docs/kich-ban-vong-doi.html` (cần PostgreSQL 16 trở lên và libfaketime cài trên máy; dùng hệ thống tạm với đồng hồ giả, không đụng database có sẵn).

## Ba lớp quyền

| Quyền | Câu hỏi | Kiểm tra ở đâu |
|---|---|---|
| Truy cập | Bạn là ai, có được vào không? | Token do IdP hoặc trang đăng nhập nội bộ ký (chữ ký, issuer, audience, hạn, scope); tài khoản đã cấp, không khoá, chưa nghỉ việc |
| Chức năng | Được làm việc gì? | Vai trò → quyền (`leave.approve`...). Tool không có quyền thì không hiện, gọi thẳng cũng bị từ chối |
| Dữ liệu | Trên ai, nhóm trường nào? | RLS trong PostgreSQL. Mỗi quyền đi kèm một phạm vi; nhóm dữ liệu nhạy cảm nằm ở bảng riêng |

Phạm vi: `SELF` (chính mình), `REPORTS` (dưới quyền trực tiếp và gián tiếp), `UNIT` (đơn vị được giao và đơn vị con), `COMPANY`.
Ví dụ quản lý có `employee.read:REPORTS` nhưng chỉ có `compensation.read:SELF`: xem được hồ sơ nhân viên, không xem được lương của họ.

Ứng dụng nối database bằng role `hr_app` chịu RLS, nên lỗi ở lớp trên không làm lộ dữ liệu ngoài phạm vi.

**Quy trình ba bước.** Lương (kể cả nhập hàng loạt), thang bậc lương, điều chuyển, bổ nhiệm và kết quả thử thách, nghỉ việc: đề nghị → giám đốc nhân sự review (`change_request_review`) →
tổng giám đốc duyệt (`change_request_decide`). Thử việc, làm thêm giờ, bảng lương, quyết toán và đánh giá định kỳ cũng qua hai người đó, nhưng có tool riêng. Database chặn việc bỏ qua bước review và việc một người giữ cả hai bước.

**Quy trình hai người.** Định danh/ngân hàng, giải trình công, người phụ thuộc, tham số bảo hiểm và thuế, nhập hồ sơ hàng loạt, đơn vị cha và *mọi thay đổi quyền*
(trừ phần của `SYSTEM_ADMIN` bên dưới) đi theo đề nghị → người khác duyệt (`change_request_decide`).
Không ai duyệt được yêu cầu về chính mình, hay yêu cầu do mình tạo mà chưa có người khác review; database cũng chặn việc này.

**Nhật ký.** Mọi lần tool chạy, kể cả bị từ chối, được ghi vào `audit_log`; giá trị nhạy cảm bị che; ứng dụng không sửa/xoá được.
(Tham số sai kiểu bị MCP SDK loại trước khi tool chạy nên không được ghi.)

### Vai trò có sẵn

| Vai trò | Tóm tắt |
|---|---|
| `EMPLOYEE` | Tự phục vụ; thấy thông tin cơ bản của đồng nghiệp trong đơn vị |
| `MANAGER` | Xem hồ sơ cơ bản, công, phép và duyệt phép, giải trình của cấp dưới; với người mình quản lý trực tiếp: trình thử việc, làm thêm giờ, điều chuyển, bổ nhiệm, xếp loại, xác nhận đơn nghỉ việc |
| `HR_STAFF` | Hồ sơ, hợp đồng, tiếp nhận, thử việc, phân ca, quỹ phép trong đơn vị được giao; sửa cây đơn vị; không xem lương |
| `CNB` | Tính, trình và ghi nhận trả bảng lương, quyết toán; đề nghị lương, thang bậc, tham số bảo hiểm và thuế; duyệt người phụ thuộc; quản lý ca và đồng bộ chấm công toàn công ty |
| `HR_DIRECTOR` | Xem toàn bộ dữ liệu nhân sự; review mọi quy trình ba bước; duyệt định danh, phép, giải trình, người phụ thuộc, nhập hồ sơ, đơn vị cha, tham số bảo hiểm và thuế; mở kỳ đánh giá, khai báo ngày lễ |
| `CEO` | Phê duyệt cuối: thử việc, làm thêm giờ, bảng lương, quyết toán, đánh giá, lương, thang bậc, điều chuyển, bổ nhiệm, nghỉ việc; xem hồ sơ cơ bản, lương và báo cáo toàn công ty |
| `SYSTEM_ADMIN` | Tạo tài khoản và gán năm vai trò dưới đây cho tài khoản đó, có hiệu lực ngay, không cần duyệt; không xem dữ liệu nhân sự |
| `ACCESS_ADMIN` / `ACCESS_APPROVER` | Đề nghị / duyệt quyền; không xem dữ liệu nhân sự |
| `AUDITOR` | Tra cứu nhật ký và cấu hình quyền |
| `ETL_SERVICE` | Tài khoản máy chạy đồng bộ chấm công |
| `OPERATOR` | IT Admin: xem màn hình vận hành; không xem dữ liệu nhân sự |

Tạo hoặc sửa vai trò ngay trong Claude bằng `role_save_propose`.

`hrm migrate` luôn tạo sẵn tài khoản `system` với vai trò `SYSTEM_ADMIN`. Tài khoản này chưa có mật khẩu nên chưa ai dùng được cho tới khi chạy
`hrm set-password system` (đăng nhập bằng trang của HRM) hoặc `hrm bootstrap-user system --external-id <sub> --name "Quản trị hệ thống" --role SYSTEM_ADMIN` (đăng nhập qua IdP).
**Người giữ tài khoản này tạo được cả người đề nghị lẫn người duyệt quyền**, nên có thể một mình đi vòng quy tắc hai người. Hãy khoá tài khoản sau khi dựng xong
(`access_user_status_set`, do `ACCESS_ADMIN` làm) và cho kiểm toán xem lại các lần gọi `system_*` trong nhật ký.

## Hành trình nhân sự

Tính năng được phát triển lần lượt từ lúc vào làm đến lúc nghỉ việc, xem [docs/ROADMAP.md](docs/ROADMAP.md).

### Nhập hàng loạt nhân viên đang làm việc

Dùng khi đưa công ty lên hệ thống. Điền hai file mẫu ([hồ sơ](docs/mau-nhap-lieu/mau-ho-so-nhan-vien.xlsx), [lương](docs/mau-nhap-lieu/mau-luong.xlsx)), rồi đưa file cho Claude và nói "nhập danh sách này".

| Danh sách | Người lập | Duyệt |
|---|---|---|
| Hồ sơ, định danh, hợp đồng | `HR_STAFF`, trong đơn vị được giao | `HR_DIRECTOR` |
| Lương, phụ cấp | `CNB` | `HR_DIRECTOR` review, `CEO` duyệt |

- `import_draft` kiểm từng dòng và lưu bản nháp; `import_submit` trình cả danh sách; `import_rows` xem từng dòng. Tối đa 500 người mỗi danh sách.
- Khi được duyệt, cả danh sách được ghi cùng lúc; có một dòng không hợp lệ thì không dòng nào được ghi.
- Danh sách lương không nhận người review, duyệt lương. Lương của họ trình riêng bằng `compensation_change_propose`; lương tổng giám đốc cần một người khác
  có `compensation.approve`.
- Sửa bản nháp bằng `mode=update`: ô trống thì giữ nguyên, dấu `-` thì xoá.
- Đọc Excel như số sẽ mất số 0 ở đầu CCCD, điện thoại, số tài khoản. Thấy nhiều dòng như vậy thì hệ thống từ chối cả lần gửi; riêng số tài khoản sai thì
  không tự nhận ra được, cần đối chiếu.
- Claude chép dữ liệu từ file, nên người lập phải đối chiếu số người và tổng tiền với file gốc trước khi trình.
- `access_user_link_propose` gắn tài khoản đã có với hồ sơ vừa nhập.
- Không nhập hàng loạt: phép đã dùng, người phụ thuộc, tài khoản đăng nhập.

### Chặng 1: Onboarding

1. Nhân sự: *"Tạo hồ sơ cho Mai, vào phòng KD1 ngày 1/3, rồi bắt đầu tiếp nhận"* → `employee_create`, `onboarding_start`.
2. Mỗi bên hỏi *"Tôi có việc gì cần làm?"* → `my_task_list`, xong thì `task_complete`.
3. Nhân sự hỏi *"Ai đang tiếp nhận bị trễ?"* → `onboarding_list`; xem một người bằng `onboarding_get`, gồm cả phần hồ sơ còn thiếu.
4. Xong mọi việc bắt buộc → `onboarding_close`.

| Người | Thấy | Làm |
|---|---|---|
| Nhân viên mới | Checklist của mình | Việc giao cho mình |
| Quản lý trực tiếp | Checklist của cấp dưới | Việc giao cho quản lý (đổi quản lý thì việc đi theo người mới) |
| Đơn vị được giao (như CNTT) | Đúng việc của đơn vị, kèm mã và tên nhân viên; không thấy hồ sơ | Việc của đơn vị |
| `HR_STAFF` trong phạm vi | Toàn bộ checklist; biết phần lương đã có hay chưa, không thấy số tiền | Bắt đầu, thêm, bỏ qua, mở lại, kết thúc |
| `HR_DIRECTOR` | Toàn công ty | Như trên, và sửa mẫu (`onboarding_template_save`) |

Hạn tính theo ngày lịch so với ngày vào làm. Hệ thống ghi nhận *đã nộp giấy tờ*, chưa lưu tệp đính kèm. Người được giao phải tự hỏi để thấy
việc; chưa có thông báo chủ động.

### Chặng 2: Thử việc

Tối đa **2 tháng**, không gia hạn (database chặn, áp dụng cả cho hợp đồng thử việc).

| Bước | Ai | Tool | Kết quả |
|---|---|---|---|
| Mở kỳ | Nhân sự | `probation_start` | Mặc định từ ngày vào làm, đủ 2 tháng |
| Mục tiêu | Quản lý trực tiếp | `probation_goals_set` | Nhân viên xem được |
| 1. Trình | **Quản lý trực tiếp** | `probation_evaluation_submit` | Kết luận đạt/không đạt, kết quả từng mục tiêu, nhận xét |
| 2. Review | **Giám đốc nhân sự** (`HR_DIRECTOR`) | `probation_evaluation_review` | Chuyển tiếp kèm ý kiến, hoặc trả lại |
| 3. Phê duyệt | **Tổng giám đốc** (`CEO`) | `probation_evaluation_approve` | Chốt đúng kết luận đã trình, hoặc trả lại |

- Bị trả lại thì quản lý trình lại từ bước 1; các lần trình trước được giữ nguyên.
- Quản lý gián tiếp không trình thay được. Người review không thể là người phê duyệt. Không ai xử lý hồ sơ của chính mình.
- Người trình được phép đồng thời là người review hoặc phê duyệt khi chính họ quản lý trực tiếp nhân viên đó; luôn có ít nhất hai người tham gia.
- Có hai phần nhận xét: *nội bộ* (nhân viên không bao giờ thấy) và *gửi nhân viên* (chỉ hiện sau khi phê duyệt).
- Kết luận không tự tạo hợp đồng hay tự cho nghỉ việc. `probation_list` với `view=follow_up` liệt kê người còn thiếu bước này.
- `my_task_list` nhắc quản lý khi còn 14 ngày, nhắc giám đốc nhân sự và tổng giám đốc khi tới lượt.

### Chặng 3: Chấm công và làm thêm giờ

```
Hệ thống chấm công ──extract──▶ khớp mã nhân viên ──load──▶ attendance_punches ──▶ bảng công (tính khi xem)
(SQL Server, MySQL, PostgreSQL) (tách bản ghi lạ)          (chỉ thêm, không sửa)     + ca + phép + lễ + giải trình + làm thêm
```

**ETL.** Chạy trong Claude bằng `attendance_sync_run`, hoặc theo lịch:

```bash
uv run hrm bootstrap-user svc-etl --external-id svc-etl --name "ETL chấm công" --role ETL_SERVICE   # một lần; seed-demo đã tạo sẵn
uv run hrm etl-attendance                                    # 3 ngày gần nhất; chạy lại không trùng
uv run hrm etl-attendance --from 2026-12-01 --to 2026-12-31  # tối đa 31 ngày mỗi lần
```

- `HR_ATTENDANCE_SOURCE=simulated` sinh dữ liệu giả. **Không đặt giá trị này ở môi trường thật.** Bỏ trống thì đồng bộ bị tắt.
- Nguồn thật (`HR_ATTENDANCE_SOURCE=database`): database SQL Server, MySQL hoặc PostgreSQL của phần mềm chấm công, đọc bằng `HR_ATTENDANCE_QUERY`; id trên máy được đổi
  sang mã nhân viên qua bảng map, ngay trong câu truy vấn. Xem [docs/DEPLOY.md](docs/DEPLOY.md), mục 4.
- Máy chấm công không có database đọc được: viết một lớp có `extract()` trong `src/hrm/integrations/attendance_source.py`; phần còn lại giữ nguyên.
  Ngày làm việc mà nguồn không có dòng nào thì không ghi nhận và báo lại, để không ai bị tính vắng oan khi máy hỏng.
- Tài khoản máy `ETL_SERVICE` chỉ nạp được dữ liệu, không đọc được hồ sơ hay bảng công.
- Ngày chưa đồng bộ hiện `no_data`, không bị tính là vắng.

**Ca.** Mặc định `HC` 08:00–17:00, nghỉ 12:00–13:00, thứ hai đến thứ sáu, áp dụng cho mọi người không được phân ca riêng. Tạo ca đặc biệt (kể cả qua đêm)
bằng `shift_create`, phân người bằng `shift_assign`. Giờ của ca không sửa được sau khi tạo, để công quá khứ không đổi. Số ngày nghỉ phép cũng tính theo ca.

**Làm thêm giờ** dùng cùng ba bước như thử việc: quản lý **trực tiếp** trình (`overtime_submit`, được nhiều người một lần) → giám đốc nhân sự review
(`overtime_review`) → tổng giám đốc duyệt (`overtime_approve`).

- Chỉ công nhận phần giờ *vừa được duyệt vừa có mặt thực tế*.
- Trình muộn vẫn được nhưng bị đánh dấu `submitted_late`. Quá 40 giờ/tháng hoặc 200 giờ/năm thì cảnh báo người duyệt, không chặn.
- Ai có tên trong yêu cầu thì không được review/duyệt yêu cầu đó.

**Giải trình và trừ công.** Nhân viên tự giải trình bằng `attendance_explain` **trước ngày 17**, quản lý hoặc giám đốc nhân sự duyệt. Dữ liệu gốc từ máy không bị sửa.

| Trường hợp | Không được duyệt | Được duyệt |
|---|---|---|
| Vào đến 8:30, ra từ 16:30 | Đủ công, không cần giải trình | |
| Vào sau 8:30 **hoặc** ra trước 16:30 | Trừ nửa công | Đủ công |
| Quên chấm một lần (coi như vi phạm mốc phía bị thiếu) | Trừ nửa công; nếu phía còn lại cũng vi phạm thì trừ một công | Đủ công |
| Vào sau 8:30 **và** ra trước 16:30 | Trừ một công | Không giải trình được; phải xin nghỉ phép bù, được duyệt thì tính là ngày phép |
| Vắng cả ngày | Trừ một công | Xin nghỉ phép bù; hoặc giải trình đủ giờ vào và ra nếu quên chấm cả hai lần |

- Ca khác áp dụng cùng mức 30 phút so với giờ vào và giờ ra của ca.
- Công ngày 16–18 không kịp hạn ngày 17 nên được giải trình tới khi bảng lương được trình. Nghỉ phép bù cũng nhận tới lúc đó.
- `my_task_list` nhắc nhân viên các ngày cần giải trình và nhắc quản lý các giải trình chờ duyệt.

**Phép năm:** 12 ngày/năm có lương, cộng 1 ngày cho mỗi 3 năm công tác (tính từ đầu năm có mốc 3 năm). Năm đầu tính theo số tháng làm việc.

### Chặng 4: Trả lương

Kỳ lương tháng M gồm công **từ ngày 19 tháng trước đến ngày 18 tháng M**, trả chậm nhất **ngày 25** (rơi vào cuối tuần hoặc ngày lễ thì sớm hơn).

```
payroll_calculate ─▶ payroll_submit ─▶ payroll_review ─▶ payroll_approve ─▶ payroll_payment_list ─▶ payroll_mark_paid
 chuyên viên lương    KHOÁ dữ liệu kỳ    GĐ nhân sự        tổng giám đốc      danh sách chuyển khoản    ghi nhận đã trả
```

- **Đủ công trả đủ tiền:** (lương + phụ cấp) × ngày được trả ÷ ngày công chuẩn của kỳ. Ngày được trả gồm công đi làm (có thể là nửa công), phép năm, nghỉ kết hôn, ngày lễ.
  Nghỉ ốm và thai sản do quỹ BHXH chi trả. Tăng lương giữa kỳ thì tính theo từng ngày.
- **Tiền làm thêm giờ chưa được tính**; bảng lương chỉ ghi số giờ đã duyệt để theo dõi.
- **Bảo hiểm, thuế** lấy từ `payroll_policies` theo ngày hiệu lực (`payroll_policy_get`). Khi luật đổi: `payroll_policy_propose`, người khác duyệt.
  Biểu thuế và tỷ lệ đóng thay đổi thì cần thêm migration.
- **Người phụ thuộc:** nhân viên `dependent_add_propose` → chuyên viên lương hoặc giám đốc nhân sự duyệt.
- Dòng lương do database tính, **không ai sửa tay được**. Ba bước phải là ba người khác nhau. Trình rồi thì công, phép, ca, mức lương của kỳ bị khoá;
  trả lại (kèm lý do) thì mở khoá.
- `blockers` chặn trình (thiếu mức lương, hợp đồng, dữ liệu công); `warnings` chỉ nhắc.
- Nhân viên xem `payslip_get` của mình sau khi được duyệt. Hệ thống không tự chuyển tiền.

Giới hạn hiện tại: mọi khoản phụ cấp đều coi là chịu thuế và đóng bảo hiểm; mọi nhân viên coi là cá nhân cư trú và thuộc diện đóng đủ ba loại bảo hiểm;
chưa có thưởng, truy lĩnh/truy thu, kinh phí công đoàn, quyết toán thuế năm.

### Chặng 5: Đánh giá định kỳ

Nửa năm một lần (`2026-H1`, `2026-H2`), xếp loại **A** vượt yêu cầu, **B** đạt, **C** chưa đạt. Kết quả **gom dần lên** theo tuyến quản lý:

```
tự đánh giá ─▶ quản lý trực tiếp xếp loại ─▶ nộp cả nhóm ─▶ cấp trên gom các nhóm, nộp tiếp ─▶ … ─▶ GĐ nhân sự review ─▶ tổng giám đốc duyệt
appraisal_self   appraisal_rate               appraisal_submit                                     appraisal_review      appraisal_approve
```

- Quản lý chỉ nộp được khi đã xếp loại hết nhóm và **mọi quản lý cấp dưới đã nộp**. Giám đốc nhân sự và tổng giám đốc xử lý một lần cho cả công ty.
- Không đồng ý thì `appraisal_return` bộ hồ sơ của một quản lý; các cấp phía trên tự mở lại để nộp lại. Cấp trên không sửa thay xếp loại.
- Quản lý được xếp loại khi nhân viên đã tự đánh giá hoặc đã quá hạn tự đánh giá.
- Cấp trên chỉ thấy xếp loại sau khi quản lý cấp dưới nộp. Không ai thấy xếp loại của mình trước khi duyệt, và không bao giờ thấy nhận xét nội bộ.
- Không tham gia: người đang thử việc, chưa có hợp đồng chính thức trong kỳ, hoặc không có quản lý trực tiếp (ví dụ tổng giám đốc).
- Nhân sự thay đổi giữa kỳ: `appraisal_roster_sync`.
- **Tăng lương, tăng bậc:** quản lý ghi đề xuất khi xếp loại (loại C không được). Sau khi duyệt, `appraisal_raise_list` là căn cứ để chuyên viên lương tạo
  `compensation_change_propose`; người duyệt lương thấy kèm các xếp loại gần nhất. Lương không tự thay đổi.

Đào tạo sẽ tích hợp từ hệ thống khác.

### Chặng 6: Điều chuyển, bổ nhiệm, tăng lương, tăng bậc

| Việc | Người trình | Công cụ |
|---|---|---|
| Điều chuyển đơn vị, quản lý, chức danh | Quản lý **trực tiếp** | `employee_transfer_propose` |
| Bổ nhiệm, thử thách **6 tháng** | Quản lý **trực tiếp** | `appointment_propose` |
| Kết quả thử thách | Quản lý **trực tiếp** | `appointment_result_propose` |
| Tăng lương, tăng bậc, phụ cấp | Chuyên viên lương | `compensation_change_propose` |
| Tạo, sửa thang bậc lương | Chuyên viên lương | `pay_grade_propose` |

Tất cả qua giám đốc nhân sự review rồi tổng giám đốc duyệt.

- **Ngày hiệu lực:** quyết định cho tương lai nằm ở trạng thái `scheduled` và tự áp dụng khi có người đầu tiên truy cập hệ thống từ ngày đó, không cần
  bộ lập lịch. Không áp dụng được (ví dụ quản lý mới đã nghỉ) thì chuyển sang `error` và báo cho giám đốc nhân sự, tổng giám đốc.
- **Bổ nhiệm** có thể kèm `team_codes`, những người sẽ báo cáo cho người được bổ nhiệm. Từ 30 ngày trước khi hết hạn, `my_task_list` nhắc quản lý trình kết quả.
  *Đạt* thì giữ vị trí. *Không đạt* thì nhân viên và đội về vị trí, quản lý cũ. Quá hạn mà chưa có kết quả thì vẫn ở trạng thái thử thách và bị nhắc quá hạn.
- Trong lúc thử thách chỉ đổi được quản lý trực tiếp, không điều chuyển hay bổ nhiệm tiếp.
- Lương và vai trò `MANAGER` **không tự đổi theo** bổ nhiệm; kết quả duyệt nhắc rõ hai việc này, và chuyên viên lương thấy trong `my_task_list`.
- **Thang bậc lương** cấu hình theo ngạch, mỗi ngạch tối đa 30 bậc, có ngày hiệu lực. Xếp lương theo ngạch và bậc thì số tiền lấy từ thang; vẫn đề nghị được mức
  thoả thuận riêng. Sửa thang không tự đổi lương người đang hưởng.
- Đề nghị về chính giám đốc nhân sự mà không có người review khác thì trình thẳng tổng giám đốc. Đề nghị do tổng giám đốc trình thì phải có người khác review.
  Lương của chính tổng giám đốc không ai trong hệ thống duyệt được, trừ khi cấp quyền duyệt cho người khác (ví dụ chủ tịch).
- Nhân sự không còn sửa trực tiếp chức danh bằng `employee_update`.

### Chặng 7: Nghỉ việc

1. Nhân viên nộp đơn (`resignation_submit`), rút được khi chưa duyệt (`resignation_withdraw`).
2. Quản lý **trực tiếp** xác nhận và ghi ý kiến, nhân viên không thấy ý kiến này (`resignation_confirm`).
3. Giám đốc nhân sự review, tổng giám đốc duyệt.
4. Bàn giao mở tự động (`offboarding_get`, `offboarding_list`, `offboarding_item_add`, `offboarding_item_update`).

Công ty cho nghỉ (hết hợp đồng, không đạt thử việc, thoả thuận) hoặc sửa ngày nghỉ đã duyệt: nhân sự dùng `employee_termination_propose`, cùng hai bước duyệt cuối.

- **Báo trước** theo Điều 35 Bộ luật Lao động 2019: 45 ngày, 30 ngày hoặc 3 ngày làm việc tuỳ hợp đồng; thử việc không cần. Thiếu thì chỉ cảnh báo ở mọi bước.
- **Bàn giao:** tài sản do nhân sự xác nhận, công việc do quản lý trực tiếp, công nợ do chuyên viên lương. Người nghỉ không tự xác nhận được.
  Số nợ chỉ được ghi nhận, không tự trừ lương. Bàn giao chưa xong không chặn ngày nghỉ hay việc trả lương.
- **Đội của người nghỉ** chuyển cho người tiếp nhận (`successor_code`) hoặc quản lý cấp trên vào ngày sau ngày làm việc cuối; tài khoản mất quyền truy cập cùng lúc.
- **Quyết toán** (`settlement_calculate` → `settlement_submit` → `settlement_review` → `settlement_approve` → `settlement_mark_paid`) tách khỏi bảng lương tháng,
  hạn 14 ngày làm việc (Điều 48). Gồm lương kỳ cuối và tiền phép năm chưa nghỉ (khoản 3 Điều 113). Database chặn trả lương hai lần cho cùng một kỳ.
  - Số phép = số ngày cả năm / 12 × số tháng thực làm; tháng làm từ 50% ngày công tính là một tháng; không làm tròn. Chỉ trừ phép năm đã duyệt.
  - Tiền một ngày phép = (lương cơ bản + phụ cấp) của tháng trước liền kề / ngày công của tháng đó. Miễn thuế TNCN trong mức luật định (Nghị định 253/2026).
  - *Đang giả định:* tiền phép không tính bảo hiểm; tính tháng thực làm theo ngày còn hợp đồng, chưa xét nghỉ không lương dài; không trả phép tồn của năm trước.
  - Chưa có: trợ cấp thôi việc (Điều 46), tự trừ công nợ.

## Chạy thử trên máy

Muốn dùng thử nhanh với Claude Desktop: cài tiện ích (extension) rồi đăng nhập, xem [docs/LAPTOP.md](docs/LAPTOP.md). Phần dưới dành cho người phát triển.

Cần Python 3.13, [uv](https://docs.astral.sh/uv/), PostgreSQL 15+.

```bash
createdb hrm
cp .env.example .env                              # sửa HR_DB_URL, HR_DB_ADMIN_URL
HR_APP_DB_PASSWORD=<mật khẩu trong HR_DB_URL> uv run hrm migrate
uv run hrm seed-demo                              # dữ liệu mẫu
uv run hrm dev-keygen
uv run hrm serve

# Kết nối Claude Code với tư cách trưởng khối kinh doanh
claude mcp add --transport http hrm http://localhost:8000/mcp \
  --header "Authorization: Bearer $(uv run hrm dev-token demo-truongkd)"
```

Tài khoản mẫu: `demo-tonggd` (tổng giám đốc), `demo-giamdoc` (giám đốc nhân sự), `demo-truongkd`, `demo-nvkd`, `demo-nvkd2`, `demo-nvit`, `demo-hrkd`, `demo-cnb`, `demo-quyen1`
(đề nghị quyền), `demo-quyen2` (duyệt quyền), `demo-kiemtoan`, `demo-vanhanh` (màn hình vận hành). Hãy thử cùng một câu, như *"lương của Phạm Văn Bán là bao nhiêu?"*, với từng người.

Test (xoá và tạo lại schema `hr` trong database test):

```bash
HR_TEST_ADMIN_URL=postgresql://<superuser>@localhost/hrm_test uv run pytest
```

## Triển khai thật

Hướng dẫn từng bước cho Google Cloud, Microsoft 365 và database chấm công: [docs/DEPLOY.md](docs/DEPLOY.md). Soát cấu hình bằng `hrm check`.

Muốn chạy hoàn toàn trong mạng nội bộ, đăng nhập bằng tên và mật khẩu trên trang của hệ thống: bản thử nghiệm ở [docs/INTERNAL.md](docs/INTERNAL.md).

Các bước dưới đây dành cho cách dùng IdP, khi đó hệ thống không giữ mật khẩu. Ở bản nội bộ, trang đăng nhập (`hrm login`) đóng vai IdP; chỉ tài khoản riêng của HRM có mật khẩu
lưu trong hệ thống, dưới dạng bản băm.

1. **IdP.** Cần một IdP hỗ trợ OAuth/OIDC với PKCE S256 phát hành access token dạng JWT.
   Đặt `HR_ISSUER`, `HR_JWKS_URL`, `HR_AUDIENCE`, `HR_IDENTITY_CLAIM`; bỏ `HR_JWKS_FILE`.
   - IdP cần hỗ trợ CIMD hoặc DCR; nếu không, tạo sẵn OAuth client rồi nhập ID/secret khi thêm connector.
   - Redirect URI: `https://claude.ai/api/mcp/auth_callback`.
   - Entra ID: `HR_IDENTITY_CLAIM=oid`, và khai báo URL máy chủ MCP làm Application ID URI.
   - Chi tiết: [Authentication for connectors](https://claude.com/docs/connectors/building/authentication).
2. **Mạng.** `HR_PUBLIC_URL` là HTTPS và khớp đúng URL nhập vào Claude. Với claude.ai, cả máy chủ MCP lẫn IdP phải truy cập được từ
   [dải IP của Anthropic](https://platform.claude.com/docs/en/api/ip-addresses); nên chỉ mở cho dải này.
3. **Hai người quản trị quyền đầu tiên** (từ đó mọi việc cấp quyền làm trong Claude); hoặc chỉ gắn tài khoản `system` rồi tạo hai người này trong Claude:
   ```bash
   uv run hrm bootstrap-user an   --external-id <sub của An>   --name "An"   --role ACCESS_ADMIN
   uv run hrm bootstrap-user binh --external-id <sub của Bình> --name "Bình" --role ACCESS_APPROVER
   ```
4. **Thêm connector** trong Claude bằng `HR_PUBLIC_URL`. Người chưa có tài khoản chỉ thấy tool `whoami`, tool này báo mã định danh để gửi quản trị quyền.

### Giới hạn cần biết

- **Xác nhận của con người nằm ở phía Claude.** Máy chủ biết *ai* gọi, không biết người đó có tự tay bấm duyệt hay không. Chỉ nên cho phép tự động
  các tool chỉ đọc. Ít nhất phải để luôn hỏi: `system_*`, `*_submit`, `*_review`, `*_approve`, `*_decide`, `*_mark_paid`, `resignation_*`, `access_user_status_set`, `personnel_move_cancel`;
  và `hrm_write` nếu dùng tiện ích Claude Desktop, vì tool này chạy được mọi chức năng ghi.
- **Dữ liệu đi vào hội thoại Claude** của người có quyền xem. Cần rà soát với bộ phận pháp chế/an toàn thông tin về lưu trữ và chuyển dữ liệu cá nhân.
- Người có quyền quản trị database vẫn vượt được RLS và sửa được nhật ký; hãy tách vai trò này và đẩy nhật ký ra hệ thống ngoài.
- Các bảng nhạy cảm chưa mã hoá ở mức cột; dùng mã hoá đĩa và sao lưu được mã hoá.
- Quỹ phép mặc định: 12 ngày/năm, +1 ngày mỗi 3 năm, năm đầu theo số tháng. Hãy đối chiếu với nội quy công ty. Không chuyển phép sang năm sau.
- Chưa có: xem [lộ trình](docs/ROADMAP.md); ngoài ra chưa có tuyển dụng, lưu tệp và thông báo chủ động.

## Thêm chức năng

1. Migration mới trong `storage/migrations/`: bảng, **bật RLS** và chính sách, thêm mã quyền. Không sửa migration đã áp dụng.
2. Hàm nghiệp vụ trong `domain/`; thao tác nhạy cảm dùng `changes.propose` và `@changes.applier`.
3. Khai báo tool trong `mcp_layer/tools.py` bằng `@m.hr_tool(tên, tiêu đề, *quyền)`. Tham số mới mặc định bị che trong nhật ký; chỉ thêm vào `AUDIT_CLEAR` nếu không nhạy cảm.
4. Test với cả người được phép và người không được phép.
5. Thêm tool vào kịch bản vòng đời (`tests/lifecycle/scenario.py`), hoặc khai báo ở `OUTSIDE` trong `tests/lifecycle/report.py` kèm tệp test; thiếu thì không ghi được trang HTML.
6. Cập nhật tài liệu liên quan trong cùng thay đổi: README, [hướng dẫn sử dụng](docs/huong-dan-su-dung.html), [lộ trình](docs/ROADMAP.md).

## Giấy phép

[MIT](LICENSE).
