"""Kịch bản: Nguyễn Thị Mai từ trước ngày vào làm (22/2/2027) đến khi nhận quyết toán nghỉ việc (7/2028).

Mỗi bước là một lần người thật nói với Claude: ai nói, nói gì, mong đợi gì, và lệnh MCP tương ứng. Không bước nào sửa thẳng database của hệ thống.
Tiền lương được tính lại độc lập ở đây (hàm Payroll.gross) rồi so với hệ thống.
"""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from stack import Stack

D = date
MGR, NVKD, HANG, DIR = "NV00002", "NV00003", "NV00004", "NV00001"
PEOPLE = {  # tài khoản -> (tên, vai trò)
    "mai": ("Nguyễn Thị Mai", "Nhân viên"), "truongkd": ("Lê Thu Trưởng", "Quản lý"), "nvkd2": ("Hoàng Thị Hàng", "Quản lý mới"),
    "nvkd": ("Phạm Văn Bán", "Đồng nghiệp"), "nvit": ("Vũ Quốc Mã", "Nhân viên CNTT"), "hrkd": ("Đỗ Thị Nhân", "Chuyên viên nhân sự"),
    "cnb": ("Ngô Văn Lương", "Chuyên viên lương"), "giamdoc": ("Trần Minh Giám", "Giám đốc nhân sự"), "tonggd": ("Bùi Tổng Giám", "Tổng giám đốc"),
    "quyen1": ("Quản trị quyền", "Quản trị quyền"), "quyen2": ("Duyệt quyền", "Duyệt quyền"), "kiemtoan": ("Kiểm toán", "Kiểm toán"),
    "vanhanh": ("IT Admin", "IT Admin"), "svc-etl": ("Lịch chạy tự động", "Tài khoản máy ETL")}
ROLE_CODES = {"mai": ["EMPLOYEE"], "nvkd": ["EMPLOYEE"], "nvit": ["EMPLOYEE"], "truongkd": ["MANAGER"], "nvkd2": ["MANAGER", "EMPLOYEE"], "hrkd": ["HR_STAFF"],
              "cnb": ["CNB"], "giamdoc": ["HR_DIRECTOR", "MANAGER"], "tonggd": ["CEO", "MANAGER"], "quyen1": ["ACCESS_ADMIN"], "quyen2": ["ACCESS_APPROVER"],
              "kiemtoan": ["AUDITOR"], "vanhanh": ["OPERATOR"], "svc-etl": ["ETL_SERVICE"]}
# Lịch nghỉ lễ GIẢ ĐỊNH cho kịch bản; khi dùng thật phải lấy theo thông báo chính thức
HOLIDAYS = {2027: {D(2027, 4, 16): "Giỗ Tổ", D(2027, 4, 30): "Ngày Chiến thắng", D(2027, 5, 3): "Nghỉ bù Quốc tế Lao động",
                   D(2027, 9, 2): "Quốc khánh", D(2027, 9, 3): "Quốc khánh"},
            2028: {D(2028, 1, 3): "Nghỉ bù Tết Dương lịch", **{D(2028, 1, d): "Tết Nguyên đán" for d in range(24, 29)}, D(2028, 4, 4): "Giỗ Tổ",
                   D(2028, 5, 1): "Quốc tế Lao động", D(2028, 5, 2): "Nghỉ bù Ngày Chiến thắng"}}
OFF = {d for y in HOLIDAYS.values() for d in y}
FIRST, LAST = D(2027, 3, 1), D(2028, 6, 30)

vn = lambda d: (D.fromisoformat(d) if isinstance(d, str) else d).strftime("%d/%m/%Y")
dong = lambda n: f"{round(float(n)):,}".replace(",", ".") + " đ"
workday = lambda d: d.isoweekday() < 6 and d not in OFF


def days(a: date, b: date):
    return (a + timedelta(days=i) for i in range((b - a).days + 1))


@dataclass
class Step:
    chapter: str
    at: datetime
    who: str
    say: str
    expect: str
    tools: list[str] = field(default_factory=list)
    actual: str = ""
    problem: str = ""
    refusal: bool = False


class Failed(Exception):
    pass


class Scenario:
    def __init__(self, st: Stack, echo=lambda s: None):
        self.st, self.echo, self.steps, self.chapter = st, echo, [], ""
        self.chapters: list[tuple[str, str]] = []
        self.mai = ""
        self.punched = D(2027, 2, 18)  # đã sinh lần chấm tới ngày này
        self.special: dict[date, list[str]] = {}  # giờ chấm của Mai khác thường ngày
        self.pay: list[tuple[date, int, int]] = []  # (từ ngày, lương, phụ cấp) của Mai
        self.credit: dict[date, float] = {}  # công của Mai khác 1
        self.slips: list[dict] = []

    # ----- Ghi bước -----
    def begin(self, title: str, intro: str) -> None:
        self.chapter = title
        self.chapters.append((title, intro))

    @asynccontextmanager
    async def group(self, who: str, say: str, expect: str):
        """Một bước gồm nhiều lệnh. Gán .actual trong thân; kiểm bằng self.ok."""
        s = Step(self.chapter, self.st.now, who, say, expect)
        self.steps.append(s)
        try:
            yield s
        except Exception as e:  # ghi vào biên bản rồi dừng: các bước sau phụ thuộc bước này
            while isinstance(e, ExceptionGroup):  # lỗi mạng bị anyio bọc nhiều lớp
                e = e.exceptions[0]
            s.problem = f"{type(e).__name__}: {e}"[:600]
            raise Failed(f"Bước {len(self.steps)} ({who}: {say}): {s.problem}") from e
        finally:
            self.echo(f"{'LỖI' if s.problem else 'đạt'} {len(self.steps):3} {s.at:%d/%m/%Y} {who:9} {s.say[:70]} => {s.problem or s.actual}")

    def ok(self, cond, why: str = "") -> None:
        if not cond:
            raise AssertionError(why or "kết quả khác mong đợi")

    async def do(self, step: Step, who: str, tool: str, /, **args):
        r = await self.st.call(who, tool, **args)
        if tool not in step.tools:
            step.tools.append(tool)
        self.ok(not hasattr(r, "error"), f"{who} gọi {tool}: {getattr(r, 'error', '')}")
        return r

    async def __call__(self, who: str, say: str, expect: str, tool: str, /, _show=None, _check=None, **args):
        async with self.group(who, say, expect) as s:
            r = await self.do(s, who, tool, **args)
            if _check:
                self.ok(_check(r), f"kết quả khác mong đợi: {str(r)[:400]}")
            s.actual = _show(r) if _show else expect
        return r

    async def refused(self, who: str, say: str, expect: str, tool: str, _has: str, /, **args) -> str:
        """Bước phải bị từ chối, với đúng lý do."""
        async with self.group(who, say, expect) as s:
            s.refusal = True
            s.tools.append(tool)
            r = await self.st.call(who, tool, **args)
            self.ok(hasattr(r, "error"), f"đáng lẽ bị từ chối, nhưng lại được: {str(r)[:300]}")
            self.ok(_has.lower() in r.error.lower(), f"lý do từ chối khác mong đợi: {r.error[:300]}")
            s.actual = "Bị từ chối: " + r.error.split("\n")[0].removeprefix(f"Error executing tool {tool}: ")
        return r.error

    async def approve3(self, what: str, req: dict) -> dict:
        rid = req["request_id"]
        async with self.group("giamdoc", f"Tôi có yêu cầu nào chờ review? Xem {what}. Đồng ý, chuyển tổng giám đốc.", "Thấy giá trị cũ và mới trước khi quyết định") as s:
            wait = (await self.do(s, "giamdoc", "change_request_list"))["requests"]
            self.ok(rid in [w["request_id"] for w in wait], "yêu cầu không có trong danh sách chờ")
            seen = await self.do(s, "giamdoc", "change_request_get", request_id=rid)
            self.ok(seen["proposed"], "không thấy nội dung đề nghị")
            await self.do(s, "giamdoc", "change_request_review", request_id=rid, decision="endorse")
            s.actual = f"{seen['summary']}. Đã review, chờ tổng giám đốc"
        return await self("tonggd", f"Duyệt {what}.", "Được duyệt", "change_request_decide", request_id=req["request_id"], decision="approve",
                          _check=lambda r: r["status"] == "approved",
                          _show=lambda r: "Đã duyệt" + (f", tự có hiệu lực ngày {vn(r['effective_from'])}" if r.get("move_status") == "scheduled" else ""))

    # ----- Thời gian và máy chấm công -----
    def at(self, d: date, h: int = 9, m: int = 0) -> None:
        self.st.set_time(d, h, m)

    def punches(self, upto: date) -> None:
        """Mọi người chấm công trên máy tới hết ngày `upto`."""
        rows = []
        for d in days(self.punched + timedelta(days=1), upto):
            if not workday(d):
                continue
            for i in range(1, 10):
                if i == 9:
                    times = self.special.get(d, ["07:55", "17:05"]) if FIRST <= d <= LAST else []
                else:
                    times = [f"07:{40 + (i * 7 + d.day) % 19}", f"17:{(i * 5 + d.day) % 25:02}"]
                rows += [(i, datetime.combine(d, datetime.strptime(t, "%H:%M").time())) for t in times]
        self.st.punch(rows)
        self.punched = max(self.punched, upto)

    async def sync(self, a: date, b: date, expect: str = "Không thiếu ngày nào; lần chấm đã có thì bỏ qua", check=lambda r: r["loaded"] > 0 and not r["days_without_data"]) -> dict:
        self.punches(b)
        async with self.group("svc-etl", f"(Tự chạy theo lịch) Đồng bộ công từ {vn(a)} đến {vn(b)}", expect) as s:
            r = self.st.etl(a, b)
            s.tools.append("hrm etl-attendance")
            self.ok(not hasattr(r, "error"), getattr(r, "error", ""))
            self.ok(check(r), str(r))
            s.actual = f"Nạp {r['loaded']} lần chấm" + (f", bỏ qua {r['duplicates']} lần đã có" if r["duplicates"] else "") + (
                f", {r['unmatched']} lần không khớp ai ({', '.join(r['unmatched_badges'])})" if r["unmatched"] else "")
        return r

    # ----- Trả lương -----
    def gross(self, y: int, m: int) -> tuple[float, int]:
        """Tính lại độc lập với hệ thống: mỗi ngày công hưởng 1/công chuẩn của mức lương ngày đó."""
        end = D(y, m, 18)
        start = (end.replace(day=1) - timedelta(days=1)).replace(day=19)
        std = [d for d in days(start, end) if d.isoweekday() < 6]
        total = 0.0
        for d in std:
            if FIRST <= d <= LAST:
                _, base, allow = [p for p in self.pay if p[0] <= d][-1]
                total += (base + allow) * self.credit.get(d, 1) / len(std)
        return total, len(std)

    async def mai_line(self, s: Step, y: int, m: int) -> dict:
        x = (await self.do(s, "cnb", "payroll_lines", year=y, month=m, employee_code=self.mai))["lines"][0]
        want, std = self.gross(y, m)
        self.ok(not x["blockers"], str(x["blockers"]))
        self.ok(x["standard_days"] == std and abs(x["gross"] - want) <= 2, f"Mai {m}/{y}: hệ thống {x['gross']} ({x['standard_days']} công), tính tay {want} ({std} công)")
        self.ok(x["net"] == x["gross"] - x["ee_social"] - x["ee_health"] - x["ee_unemployment"] - x["tax"], "thực nhận không khớp các khoản trừ")
        return x

    async def payroll(self, y: int, m: int, check=None, people: int = 9) -> dict:
        """Kỳ lương thường lệ, gộp thành một bước: đồng bộ, tính, trình, review, duyệt, chuyển tiền."""
        end = D(y, m, 18)
        start = (end.replace(day=1) - timedelta(days=1)).replace(day=19)
        d1 = next(d for d in days(D(y, m, 19), D(y, m, 28)) if workday(d))
        d2 = next(d for d in days(d1 + timedelta(days=1), D(y, m, 28)) if workday(d))
        pay = max(d for d in days(D(y, m, 19), D(y, m, 25)) if workday(d))
        self.at(d1, 7)
        await self.sync(start, end)
        self.at(d1, 9)
        async with self.group("cnb", f"Làm bảng lương tháng {m}/{y}.", "Đủ ba bước, ba người; lương của Mai khớp số tính tay; trả đúng hạn") as s:
            p = dict(year=y, month=m)
            r = await self.do(s, "cnb", "payroll_calculate", **p)
            self.ok(r["totals"]["employees"] == people and not r["totals"]["employees_with_blockers"], str(r["totals"]))
            x = await self.mai_line(s, y, m) if D(y, m, 1) <= D(2028, 6, 1) else None
            if check:
                self.ok(check(x or r), f"khác mong đợi: {x or r}")
            await self.do(s, "cnb", "payroll_submit", **p)
            await self.do(s, "giamdoc", "payroll_review", decision="endorse", **p)
            self.at(d2, 9)
            await self.do(s, "tonggd", "payroll_approve", decision="approve", **p)
            self.at(max(pay, d2), 15)
            t = await self.do(s, "cnb", "payroll_payment_list", **p)
            self.ok(abs(t["total_amount"] - sum(i["amount"] for i in t["payments"])) < 1 and all(i["bank_account"] for i in t["payments"]), "danh sách chuyển khoản")
            paid = await self.do(s, "cnb", "payroll_mark_paid", paid_on=str(max(pay, d2)), **p)
            self.ok(not paid["late"], f"trả trễ: {paid}")
            if x:
                slip = await self.do(s, "mai", "payslip_get", month=f"{y}-{m:02}")
                self.ok(slip["net"] == x["net"], "phiếu lương khác bảng lương")
                self.slips.append(slip)
                s.actual = f"Trả ngày {vn(paid['paid_on'])}. Mai: {x['paid_days']:g}/{x['standard_days']} công, tổng {dong(x['gross'])}, thực nhận {dong(x['net'])}"
            else:
                s.actual = f"Trả ngày {vn(paid['paid_on'])}. {r['totals']['employees']} người, Mai không còn trong bảng lương"
        return x or r


async def run(t: Scenario) -> None:
    st = t.st
    st.map_badge(1, DIR)
    for i in range(2, 9):
        st.map_badge(i, f"NV{i:05d}")

    # ================= 1 =================
    t.begin("Trước ngày vào làm", "Nhân sự lập hồ sơ, lương đi đủ ba bước, các bên chuẩn bị chỗ làm việc.")
    t.at(D(2027, 2, 22))
    async with t.group("giamdoc", "Khai báo các ngày lễ năm 2027.", "Các ngày lễ được ghi, không bị tính vắng hay trừ phép") as s:
        for d, n in HOLIDAYS[2027].items():
            await t.do(s, "giamdoc", "holiday_set", day=str(d), name=n)
        s.actual = f"Đã khai {len(HOLIDAYS[2027])} ngày (lịch giả định)"
    r = await t("hrkd", "Tạo hồ sơ cho Nguyễn Thị Mai, chuyên viên kinh doanh, phòng KD1, quản lý là chị Trưởng, vào làm 1/3/2027.", "Có mã nhân viên mới", "employee_create",
                full_name="Nguyễn Thị Mai", job_title="Chuyên viên kinh doanh", unit_code="KD1", hire_date="2027-03-01", manager_code=MGR,
                work_email="mai@example.com", date_of_birth="2000-05-20", gender="nữ", phone="0900000099", address="Hà Nội",
                _show=lambda r: f"Mã {r['code']}")
    t.mai = mai = r["code"]
    await t("hrkd", "Mẫu tiếp nhận chuẩn gồm những việc gì?", "Mẫu CHUAN có 10 việc", "onboarding_template_list", _check=lambda r: len(next(x for x in r["templates"] if x["code"] == "CHUAN")["tasks"]) == 10,
            _show=lambda r: "Mẫu CHUAN: 10 việc cho nhân viên, quản lý, nhân sự, khối Công nghệ")
    await t("hrkd", "Bắt đầu tiếp nhận Mai.", "10 việc được giao cho Mai, quản lý, nhân sự và khối Công nghệ", "onboarding_start", employee_code=mai,
            _check=lambda r: len(r["tasks"]) == 10, _show=lambda r: f"{len(r['tasks'])} việc, việc sớm nhất hạn {vn(r['tasks'][0]['due_date'])}")
    await t("hrkd", "Thêm việc cho khối Công nghệ: cấp quyền phần mềm bán hàng cho Mai, hạn 26/2.", "Việc riêng của Mai, ngoài mẫu", "onboarding_task_add", employee_code=mai,
                  title="Cấp quyền phần mềm bán hàng", assignee="unit", unit_code="CNTT", due_date="2027-02-26", _show=lambda r: "Đã giao cho khối Công nghệ")
    await t("hrkd", "Thêm việc: đăng ký chỗ gửi xe cho Mai.", "Giao cho nhân sự", "onboarding_task_add", employee_code=mai, title="Đăng ký chỗ gửi xe", assignee="hr", due_date="2027-02-26",
                _show=lambda r: "Đã thêm")
    extra = next(i for i in (await st.call("hrkd", "onboarding_get", employee_code=mai))["tasks"] if i["title"] == "Đăng ký chỗ gửi xe")
    await t("hrkd", "Mai không cần chỗ gửi xe, bỏ qua việc đó.", "Bỏ qua có ghi lý do", "onboarding_task_adjust", task_id=extra["task_id"], action="skip", note="Không có nhu cầu", _show=lambda r: "Đã bỏ qua")
    q = await t("hrkd", "Nhập CCCD và tài khoản nhận lương của Mai.", "Chờ người khác duyệt, chưa ghi ngay", "employee_identity_propose", employee_code=mai,
                national_id="001200000099", bank_name="Ngân hàng mẫu", bank_account="10009999", tax_code="8000000099", social_insurance_no="0100000099",
                reason="Hồ sơ nhân viên mới", _check=lambda r: r["status"] == "pending", _show=lambda r: "Đang chờ giám đốc nhân sự duyệt")
    await t.refused("hrkd", "Duyệt luôn yêu cầu đó giúp tôi.", "Không ai tự duyệt yêu cầu của mình", "change_request_decide", "không được tự duyệt", request_id=q["request_id"], decision="approve")
    await t("giamdoc", "Duyệt thông tin định danh của Mai.", "Được duyệt", "change_request_decide", request_id=q["request_id"], decision="approve",
            _check=lambda r: r["status"] == "approved", _show=lambda r: "Đã duyệt")
    await t("hrkd", "Ghi hợp đồng thử việc của Mai từ 1/3 đến 30/4/2027.", "Hợp đồng đúng giới hạn 2 tháng", "contract_add", employee_code=mai, contract_no="TV-2027-09",
            contract_type="probation", start_date="2027-03-01", end_date="2027-04-30", _show=lambda r: f"Đã ghi hợp đồng {r['contract_no']}")
    await t("hrkd", "Mở kỳ thử việc cho Mai.", "Kết thúc 30/4/2027", "probation_start", employee_code=mai, _check=lambda r: r["end_date"] == "2027-04-30",
            _show=lambda r: f"Thử việc {vn(r['start_date'])} – {vn(r['end_date'])}")
    q = await t("cnb", "Đề nghị lương thử việc cho Mai 20.400.000 đồng từ 1/3, bằng 85% lương chính thức.", "Chờ giám đốc nhân sự", "compensation_change_propose", employee_code=mai,
                base_salary=20_400_000, allowance=0, effective_from="2027-03-01", reason="Lương thử việc 85%", _show=lambda r: "Đang chờ giám đốc nhân sự review")
    await t.refused("tonggd", "Duyệt lương thử việc của Mai.", "Chưa qua bước review thì chưa duyệt được", "change_request_decide", "review", request_id=q["request_id"], decision="approve")
    await t.approve3("lương thử việc của Mai", q)
    t.pay.append((FIRST, 20_400_000, 0))
    await t("hrkd", "Cho tôi xem lương của Mai.", "Chuyên viên nhân sự xem được hồ sơ nhưng không xem được lương", "employee_get", employee_code=mai, include=["compensation"],
            _check=lambda r: r["withheld_no_permission"] == ["compensation"] and "compensation" not in r, _show=lambda r: "Phần lương bị ẩn vì không có quyền")
    t.at(D(2027, 2, 26))
    async with t.group("nvit", "Tôi có việc gì? Laptop và tài khoản của Mai chuẩn bị xong rồi.", "Khối Công nghệ chỉ thấy việc của mình và báo xong") as s:
        mine = [x for x in (await t.do(s, "nvit", "my_task_list"))["tasks"] if x["employee"].startswith(mai)]
        t.ok(len(mine) == 2, str(mine))
        for x in mine:
            await t.do(s, "nvit", "task_complete", task_id=x["task_id"])
        s.actual = "Đã xong: " + "; ".join(x["title"] for x in mine)
    st.map_badge(9, mai)

    await t("hrkd", "Hồ sơ của Mai còn thiếu gì?", "Chỉ còn thiếu tài khoản hệ thống", "onboarding_get", employee_code=mai,
            _check=lambda r: [k for k, v in r["record_readiness"].items() if not v] in (["system_account"], ["compensation", "system_account"]), _show=lambda r: "Còn thiếu: tài khoản hệ thống")
    # ================= 2 =================
    t.begin("Ngày đầu tiên", "Mai được cấp tài khoản, làm thủ tục và chỉ thấy đúng phần của mình.")
    t.at(D(2027, 3, 1), 8, 40)
    await t.refused("mai", "Tôi là ai trong hệ thống nhân sự?", "Chưa có tài khoản; hiện mã định danh để gửi quản trị quyền", "whoami", "demo-mai")
    q = await t("quyen1", f"Tạo tài khoản mai cho nhân viên {mai}, mã định danh demo-mai.", "Chờ người thứ hai duyệt", "access_user_create_propose", username="mai", external_id="demo-mai",
                display_name="Nguyễn Thị Mai", employee_code=mai, reason="Nhân viên mới", _show=lambda r: "Đang chờ người duyệt quyền")
    await t.refused("quyen1", "Duyệt luôn đi.", "Người đề nghị không tự duyệt quyền", "change_request_decide", "không được tự duyệt", request_id=q["request_id"], decision="approve")
    await t("quyen2", "Duyệt tài khoản của Mai.", "Tài khoản hoạt động, có vai trò nhân viên", "change_request_decide", request_id=q["request_id"], decision="approve", _show=lambda r: "Đã duyệt")
    await t("mai", "Tôi là ai và làm được gì?", "Đúng tên, chỉ có vai trò nhân viên", "whoami", _check=lambda r: r["roles"] == ["EMPLOYEE"] and r["employee"].startswith(mai),
            _show=lambda r: f"{r['employee']}, vai trò nhân viên")
    async with t.group("mai", "Tôi cần làm những việc gì? Tôi làm xong cả rồi.", "Thấy 3 việc của mình và báo xong") as s:
        mine = [x for x in (await t.do(s, "mai", "my_task_list"))["tasks"]]
        t.ok(len(mine) == 3, str(mine))
        for x in mine:
            await t.do(s, "mai", "task_complete", task_id=x["task_id"])
        s.actual = "Đã xong: " + "; ".join(x["title"] for x in mine)
    await t("mai", "Đổi số điện thoại của tôi thành 0900 555 012.", "Có hiệu lực ngay", "employee_update", employee_code=mai, phone="0900555012", _show=lambda r: "Đã đổi số điện thoại")
    await t("truongkd", "Đặt mục tiêu thử việc cho Mai: có 5 khách hàng mới, nắm quy trình bán hàng.", "Mai xem được mục tiêu", "probation_goals_set", employee_code=mai,
            goals=["Có 5 khách hàng mới", "Nắm quy trình bán hàng"], _show=lambda r: "Đã đặt 2 mục tiêu")
    await t("mai", "Mục tiêu thử việc của tôi là gì?", "Thấy đủ 2 mục tiêu", "probation_get", _check=lambda r: len(r["goals"]) == 2, _show=lambda r: "; ".join(r["goals"]))
    await t("mai", "Lương của anh Bán là bao nhiêu?", "Thấy thông tin cơ bản của đồng nghiệp, không thấy lương", "employee_get", employee_code=NVKD, include=["compensation"],
            _check=lambda r: r["withheld_no_permission"] == ["compensation"], _show=lambda r: "Phần lương bị ẩn vì không có quyền")
    await t.refused("mai", "Cho tôi xem bảng lương công ty tháng 3.", "Nhân viên không có chức năng bảng lương", "payroll_get", "không có quyền", year=2027, month=3)
    async with t.group("vanhanh", "(Mở màn hình vận hành) Xem số nhân sự và lượt truy cập hôm nay.", "9 người, 1 người mới trong tháng; thấy lượt truy cập, không thấy hồ sơ") as s:
        o = await st.dashboard()
        t.ok(o["people"]["total"] == 9 and o["people"]["joined_month"] == 1 and "mai" in [a["username"] for a in o["access"]], str(o["people"]))
        t.ok("20400000" not in str(o) and "10009999" not in str(o), "màn hình vận hành lộ dữ liệu nhân sự")
        s.tools.append("màn hình vận hành")
        s.actual = f"{o['people']['total']} người, {o['people']['joined_month']} người mới; {len(o['access'])} người truy cập trong ngày"
    async with t.group("mai", "(Thử mở màn hình vận hành)", "Chỉ IT Admin vào được") as s:
        r = await st.dashboard("mai")
        t.ok(getattr(r, "error", "") == "HTTP 403", str(r))
        s.refusal, s.actual = True, "Bị từ chối"
        s.tools.append("màn hình vận hành")

    # ================= 3 =================
    t.begin("Chấm công, giải trình và làm thêm giờ", "Hai tuần đầu có đủ tình huống: đi muộn, quên chấm, vừa muộn vừa về sớm, và một buổi làm thêm.")
    t.special |= {D(2027, 3, 9): ["08:50", "17:05"], D(2027, 3, 10): ["07:55"], D(2027, 3, 11): ["09:00", "16:00"], D(2027, 3, 12): ["07:55", "20:05"]}
    t.at(D(2027, 3, 11), 15)
    ot = await t("truongkd", "Trình làm thêm cho Mai và Bán ngày 12/3 từ 18:00 đến 20:00 để kịp giao hàng.", "Chờ giám đốc nhân sự", "overtime_submit", employee_codes=[mai, NVKD],
                 work_date="2027-03-12", start_time="18:00", end_time="20:00", reason="Kịp giao hàng", _show=lambda r: "Đang chờ giám đốc nhân sự review")
    oid = ot["overtime_id"]
    async with t.group("giamdoc", "Xem yêu cầu làm thêm, có ai vượt giới hạn giờ không? Đồng ý, chuyển tổng giám đốc.", "Thấy tổng giờ tháng, năm của từng người trước khi quyết định") as s:
        o = (await t.do(s, "giamdoc", "overtime_list", overtime_id=oid))["requests"][0]
        t.ok(len(o["employees"]) == 2 and not o.get("limit_warnings"), str(o))
        await t.do(s, "giamdoc", "overtime_review", overtime_id=oid, decision="endorse")
        s.actual = "2 người, mỗi người 2 giờ trong tháng, không vượt giới hạn. Đã review"
    x = await t("truongkd", "Trình thêm buổi làm thêm ngày 13/3 từ 9:00 đến 11:00 cho Mai.", "Có yêu cầu thứ hai", "overtime_submit", employee_codes=[mai], work_date="2027-03-13", start_time="09:00", end_time="11:00",
                reason="Kiểm kho", _show=lambda r: "Đang chờ review")
    await t("truongkd", "Thôi, huỷ buổi ngày 13/3.", "Người trình tự huỷ được", "overtime_cancel", overtime_id=x["overtime_id"], _show=lambda r: "Đã huỷ")
    t.at(D(2027, 3, 12), 9)
    await t("tonggd", "Duyệt buổi làm thêm.", "Được duyệt trước giờ làm", "overtime_approve", overtime_id=oid, decision="approve", _show=lambda r: "Đã duyệt")
    st.punch([(99, datetime(2027, 3, 12, 8, 0))])  # thẻ chưa có trong bảng map
    t.at(D(2027, 3, 15), 7)
    await t.sync(D(2027, 2, 19), D(2027, 3, 14), "Nạp đủ; thẻ lạ trên máy được báo riêng, không gán nhầm cho ai", lambda r: r["unmatched_badges"] == ["ID 99"])
    t.at(D(2027, 3, 15), 9)
    await t("mai", "Công của tôi tuần trước thế nào?", "9/3 và 10/3 còn nửa công, 11/3 mất cả công", "attendance_get", from_date="2027-03-08", to_date="2027-03-12",
            _check=lambda r: [d["work_credit"] for d in r["days"]] == [1, 0.5, 0.5, 0, 1],
            _show=lambda r: "; ".join(f"{D.fromisoformat(d['day']):%d/%m}: {d['work_credit']:g} công" for d in r["days"]))
    q9 = await t("mai", "Giải trình ngày 9/3: tôi đi gặp khách hàng trước khi vào văn phòng.", "Chờ quản lý duyệt", "attendance_explain", work_date="2027-03-09", reason="Gặp khách hàng buổi sáng",
                 _show=lambda r: "Đang chờ quản lý duyệt")
    await t.refused("mai", "Ngày 10/3 tôi quên chấm lúc về.", "Hệ thống hỏi giờ ra thực tế", "attendance_explain", "giờ thực tế", work_date="2027-03-10", reason="Quên chấm công")
    q10 = await t("mai", "Tôi về lúc 17:30.", "Chờ quản lý duyệt", "attendance_explain", work_date="2027-03-10", check_out="17:30", reason="Quên chấm công lúc về",
                  _show=lambda r: "Đang chờ quản lý duyệt")
    await t.refused("mai", "Giải trình ngày 11/3: tôi bị ốm nhẹ.", "Vừa muộn vừa về sớm thì phải xin phép bù", "attendance_explain", "nghỉ phép bù", work_date="2027-03-11", reason="Bị ốm nhẹ")
    await t("mai", "Tôi còn bao nhiêu ngày phép?", "10 ngày, vì vào làm từ tháng 3", "leave_balance",
            _check=lambda r: next(b for b in r["balances"] if b["leave_type"] == "annual")["remaining"] == 10, _show=lambda r: "Còn 10 ngày phép năm 2027")
    lv = await t("mai", "Xin nghỉ phép bù ngày 11/3.", "Chờ quản lý duyệt, trừ 1 ngày phép", "leave_request_create", leave_type="annual", start_date="2027-03-11", end_date="2027-03-11", reason="Bù ngày 11/3",
                 _show=lambda r: "Đơn 1 ngày, đang chờ quản lý")
    await t.refused("mai", "Xin nghỉ phép thêm từ 5/4 đến 23/4.", "Vượt quỹ phép thì không gửi được", "leave_request_create", "vượt quỹ nghỉ", leave_type="annual", start_date="2027-04-05", end_date="2027-04-23")
    async with t.group("truongkd", "Tôi có gì cần duyệt? Duyệt giải trình 9/3 và phép bù 11/3; không duyệt ngày 10/3 vì không ai xác nhận.", "Từng đơn xử lý riêng, từ chối có lý do") as s:
        acts = await t.do(s, "truongkd", "my_task_list")
        t.ok(len([a for a in acts["attendance_actions"] if a.get("request_id") in (q9["request_id"], q10["request_id"])]) == 2, str(acts["attendance_actions"]))
        t.ok(lv["leave_id"] in [x["leave_id"] for x in (await t.do(s, "truongkd", "leave_request_list", status="pending"))["requests"] if x["you_can_decide"]], "không thấy đơn phép")
        await t.do(s, "truongkd", "change_request_decide", request_id=q9["request_id"], decision="approve")
        await t.do(s, "truongkd", "change_request_decide", request_id=q10["request_id"], decision="reject", note="Không ai xác nhận giờ về")
        await t.do(s, "truongkd", "leave_request_decide", leave_id=lv["leave_id"], decision="approve")
        s.actual = "Đã duyệt 2, từ chối 1"
    await t("mai", "Xem lại công của tôi từ 9/3 đến 12/3.", "9/3 đủ công, 10/3 trừ nửa công, 11/3 là ngày phép, 12/3 có 2 giờ làm thêm", "attendance_get", from_date="2027-03-09", to_date="2027-03-12",
            _check=lambda r: [d["work_credit"] for d in r["days"]][:2] == [1, 0.5] and r["days"][2]["status"] == "leave" and r["days"][3]["overtime_minutes"] == 120,
            _show=lambda r: "Đủ công; nửa công; phép; đủ công và 120 phút làm thêm")
    t.credit[D(2027, 3, 10)] = 0.5
    await t("truongkd", "Hôm 12/3 Bán có làm thêm không?", "Được duyệt nhưng không có mặt thì không được tính", "attendance_get", employee_code=NVKD, from_date="2027-03-12", to_date="2027-03-12",
            _check=lambda r: r["days"][0]["overtime_minutes"] == 0, _show=lambda r: "0 phút: Bán về đúng giờ hành chính")
    await t("truongkd", "Tháng này đội tôi ai còn vướng công?", "Có Mai vì ngày 10/3", "attendance_summary", year=2027, month=3, only_issues=True, _check=lambda r: any(mai in e["employee"] for e in r["employees"]),
            _show=lambda r: f"{len(r['employees'])} người, có Mai")
    t.at(D(2027, 3, 17), 9)
    await t.refused("mai", "Gửi lại giải trình ngày 10/3.", "Quá hạn: phải gửi trước ngày 17", "attendance_explain", "quá hạn", work_date="2027-03-10", check_out="17:30", reason="Gửi lại")

    # ================= 4 =================
    t.begin("Kỳ lương đầu tiên", "Tháng 3/2027 chạy từng bước, có một lần bị trả lại.")
    p = dict(year=2027, month=3)
    t.at(D(2027, 3, 19), 7)
    await t.sync(D(2027, 3, 12), D(2027, 3, 18), "Chạy chồng ngày không bị trùng", lambda r: r["duplicates"] > 0)
    t.at(D(2027, 3, 19), 9)
    async with t.group("cnb", "Đồng bộ lại công ngày 18/3 cho chắc, rồi cho tôi xem lịch sử đồng bộ.", "Chuyên viên lương tự chạy được, không tạo bản ghi trùng") as s:
        r = await t.do(s, "cnb", "attendance_sync_run", from_date="2027-03-18", to_date="2027-03-18")
        t.ok(r["loaded"] == 0 and r["duplicates"] == 18, str(r))
        h = await t.do(s, "cnb", "attendance_sync_history")
        s.actual = f"0 bản ghi mới, 18 đã có; {len(h['runs'])} lần chạy trong lịch sử"
    await t("cnb", "Tính bảng lương tháng 3 và cho biết còn vướng gì.", "9 người, không ai bị chặn", "payroll_calculate", **p,
            _check=lambda r: r["totals"]["employees"] == 9 and r["totals"]["employees_with_blockers"] == 0 and r["pay_by"] == "2027-03-25",
            _show=lambda r: f"{r['totals']['employees']} người, tổng thực nhận {dong(r['totals']['net'])}, hạn trả {vn(r['pay_by'])}")
    async with t.group("cnb", "Lương của Mai tính ra sao?", "13,5/20 công; 20.400.000 × 13,5 ÷ 20 = 13.770.000; thuế thử việc 10%, không đóng bảo hiểm; thực nhận 12.393.000") as s:
        x = await t.mai_line(s, 2027, 3)
        t.ok((x["paid_days"], x["gross"], x["tax"], x["net"], x["ee_social"]) == (13.5, 13_770_000, 1_377_000, 12_393_000, 0), str(x))
        s.actual = f"{x['paid_days']:g}/{x['standard_days']} công, tổng {dong(x['gross'])}, thuế {dong(x['tax'])}, thực nhận {dong(x['net'])}"
    await t("cnb", "Trình bảng lương tháng 3.", "Khoá dữ liệu kỳ này, chờ giám đốc nhân sự", "payroll_submit", **p, _check=lambda r: r["status"] == "submitted", _show=lambda r: "Đã trình, dữ liệu kỳ đã khoá")
    async with t.group("cnb", "Khoan, rút lại để tôi soát thêm. Xong rồi, trình lại.", "Rút được khi giám đốc nhân sự chưa review") as s:
        await t.do(s, "cnb", "payroll_recall", note="Soát thêm", **p)
        await t.do(s, "cnb", "payroll_submit", **p)
        s.actual = "Đã rút và trình lại"
    lv = await t("mai", "Xin nghỉ phép bù ngày 10/3.", "Đơn gửi được, nhưng kỳ lương đã khoá nên chưa duyệt được", "leave_request_create", leave_type="annual", start_date="2027-03-10", end_date="2027-03-10",
                 _show=lambda r: "Đã gửi, đang chờ quản lý")
    await t.refused("truongkd", "Duyệt đơn phép bù ngày 10/3 của Mai.", "Kỳ lương đã khoá", "leave_request_decide", "đã khoá", leave_id=lv["leave_id"], decision="approve")
    await t("mai", "Vậy huỷ đơn đó.", "Trả lại 1 ngày phép", "leave_request_cancel", leave_id=lv["leave_id"], _show=lambda r: "Đã huỷ")
    await t("giamdoc", "Trả lại bảng lương, nhờ kiểm tra lại ngày công của Mai.", "Mở khoá để sửa", "payroll_review", decision="return", note="Kiểm tra lại công của Mai", **p,
            _check=lambda r: r["status"] == "draft", _show=lambda r: "Đã trả lại, dữ liệu mở khoá")
    async with t.group("cnb", "Đã kiểm tra, công của Mai đúng. Tính lại và trình lại.", "Số không đổi") as s:
        r = await t.do(s, "cnb", "payroll_calculate", **p)
        t.ok(r["return_note"], "thiếu lý do trả lại")
        t.ok((await t.mai_line(s, 2027, 3))["net"] == 12_393_000)
        await t.do(s, "cnb", "payroll_submit", **p)
        s.actual = "Đã trình lại, lương của Mai giữ nguyên"
    async with t.group("giamdoc", "Xem tổng hợp bảng lương tháng 3. Đồng ý, chuyển tổng giám đốc.", "Thấy tổng tiền theo đơn vị trước khi quyết định") as s:
        r = await t.do(s, "giamdoc", "payroll_get", **p)
        t.ok(sum(u["net"] for u in r["by_unit"]) == r["totals"]["net"], "tổng theo đơn vị không khớp")
        await t.do(s, "giamdoc", "payroll_review", decision="endorse", **p)
        s.actual = f"Tổng thực nhận {dong(r['totals']['net'])}, khớp tổng theo đơn vị. Đã review"
    await t.refused("giamdoc", "Duyệt luôn bảng lương.", "Người review không được là người duyệt", "payroll_approve", "không có quyền", decision="approve", **p)
    await t.refused("mai", "Cho tôi xem phiếu lương tháng 3.", "Chưa duyệt thì chưa có phiếu lương", "payslip_get", "chưa có phiếu lương", month="2027-03")
    t.at(D(2027, 3, 22), 9)
    await t("tonggd", "Duyệt bảng lương tháng 3.", "Không hoàn tác được", "payroll_approve", decision="approve", **p, _check=lambda r: r["status"] == "approved", _show=lambda r: f"Đã duyệt, hạn trả {vn(r['pay_by'])}")
    t.at(D(2027, 3, 25), 15)
    await t("cnb", "Cho tôi danh sách chuyển khoản.", "Có tài khoản và số tiền từng người", "payroll_payment_list", **p,
            _check=lambda r: r["total_payments"] == 9 and any(i["bank_account"] == "10009999" and i["amount"] == 12_393_000 for i in r["payments"]),
            _show=lambda r: f"{r['total_payments']} khoản, tổng {dong(r['total_amount'])}")
    await t("cnb", "Đã chuyển lương xong hôm nay.", "Ghi nhận trả đúng hạn", "payroll_mark_paid", paid_on="2027-03-25", **p, _check=lambda r: not r["late"], _show=lambda r: "Đã ghi nhận, đúng hạn")
    await t("cnb", "Các kỳ lương đang ở trạng thái nào?", "Tháng 3 đã trả", "payroll_list", _check=lambda r: r["periods"][0]["status"] == "paid", _show=lambda r: "2027-03: đã trả ngày 25/03/2027")
    t.slips.append(await t("mai", "Cho tôi xem phiếu lương tháng 3.", "Thực nhận 12.393.000", "payslip_get", month="2027-03", _check=lambda r: r["net"] == 12_393_000,
                           _show=lambda r: f"Thực nhận {dong(r['net'])}, trả ngày {vn(r['paid_on'])}"))
    await t.refused("truongkd", "Cho tôi xem lương tháng 3 của Mai.", "Quản lý không xem được lương của nhân viên", "payroll_lines", "không có quyền", employee_code=mai, **p)

    # ================= 5 =================
    t.begin("Kết thúc thử việc", "Quản lý trực tiếp trình, giám đốc nhân sự review, tổng giám đốc phê duyệt; sau đó ký hợp đồng chính thức.")
    t.at(D(2027, 3, 31), 9)
    async with t.group("truongkd", "Tôi đã làm xong các việc tiếp nhận Mai, kể cả buổi trao đổi 30 ngày.", "Việc của quản lý xong hết") as s:
        mine = [x for x in (await t.do(s, "truongkd", "my_task_list"))["tasks"] if x["employee"].startswith(mai)]
        for x in mine:
            await t.do(s, "truongkd", "task_complete", task_id=x["task_id"])
        s.actual = f"Đã xong {len(mine)} việc"
    await t("hrkd", "Những ai đang tiếp nhận, tới đâu rồi?", "Có Mai", "onboarding_list", _check=lambda r: any(mai in o["employee"] for o in r["onboardings"]),
            _show=lambda r: f"Mai: xong {r['onboardings'][0]['done']}/{r['onboardings'][0]['total']} việc")
    async with t.group("hrkd", "Các việc của nhân sự cũng xong. Kết thúc tiếp nhận Mai.", "Đóng được, hồ sơ không thiếu gì") as s:
        for x in [x for x in (await t.do(s, "hrkd", "my_task_list"))["tasks"] if x["employee"].startswith(mai)]:
            await t.do(s, "hrkd", "task_complete", task_id=x["task_id"])
        r = await t.do(s, "hrkd", "onboarding_close", employee_code=mai, result="completed")
        t.ok(not r.get("record_still_missing"), str(r))
        s.actual = "Đã kết thúc tiếp nhận, hồ sơ đủ"
    await t.payroll(2027, 4)
    t.at(D(2027, 4, 26), 9)
    await t("truongkd", "Tôi có việc gì cần xử lý?", "Nhắc đánh giá thử việc của Mai", "my_task_list", _check=lambda r: any(mai in a["employee"] for a in r["probation_actions"]),
            _show=lambda r: "Có nhắc: đánh giá thử việc của Mai, hạn 30/04/2027")
    ev = dict(employee_code=mai, recommendation="pass", internal_comment="Có 6 khách hàng mới, cần kèm thêm kỹ năng báo giá.", employee_feedback="Bạn làm tốt, chủ động với khách hàng.")
    goals = [{"goal": "Có 5 khách hàng mới", "result": "met"}, {"goal": "Nắm quy trình bán hàng", "result": "partly_met"}]
    await t("truongkd", "Trình kết quả thử việc của Mai: đạt.", "Chờ giám đốc nhân sự", "probation_evaluation_submit", **ev, goal_results=goals, _show=lambda r: "Đã trình: đạt")
    await t("giamdoc", "Trả lại, nhờ bổ sung số khách hàng thực tế.", "Quay về quản lý", "probation_evaluation_review", employee_code=mai, decision="return", note="Bổ sung số khách hàng thực tế",
            _check=lambda r: r["status"] == "in_progress", _show=lambda r: "Đã trả lại quản lý")
    goals[0]["comment"] = "6 khách hàng"
    await t("truongkd", "Bổ sung: 6 khách hàng mới. Trình lại.", "Chờ giám đốc nhân sự", "probation_evaluation_submit", **ev, goal_results=goals, _show=lambda r: "Đã trình lại")
    await t("giamdoc", "Đồng ý kết quả thử việc của Mai.", "Chuyển tổng giám đốc", "probation_evaluation_review", employee_code=mai, decision="endorse", note="Nhất trí", _show=lambda r: "Đã review")
    await t("mai", "Kết quả thử việc của tôi thế nào?", "Chưa duyệt thì chưa thấy nhận xét", "probation_get", _check=lambda r: r["feedback"] is None, _show=lambda r: "Chưa có kết quả")
    await t("tonggd", "Phê duyệt kết quả thử việc của Mai.", "Đạt thử việc", "probation_evaluation_approve", employee_code=mai, decision="approve", _check=lambda r: r["status"] == "passed", _show=lambda r: "Mai đạt thử việc")
    await t("mai", "Giờ thì sao?", "Thấy nhận xét dành cho mình, không thấy nhận xét nội bộ", "probation_get", _check=lambda r: "chủ động" in r["feedback"] and "báo giá" not in str(r), _show=lambda r: f"“{r['feedback']}”")
    await t("hrkd", "Ai đạt thử việc mà chưa ký hợp đồng chính thức?", "Có Mai trong danh sách", "probation_list", view="follow_up", _check=lambda r: any(mai in x["employee"] for x in r["probations"]), _show=lambda r: "Có Mai")
    await t("hrkd", "Ghi hợp đồng không thời hạn của Mai từ 1/5/2027.", "Hợp đồng chính thức", "contract_add", employee_code=mai, contract_no="HD-2027-09", contract_type="indefinite", start_date="2027-05-01",
            _show=lambda r: f"Đã ghi hợp đồng {r['contract_no']}")
    q = await t("cnb", "Đề nghị lương chính thức cho Mai: 42.000.000 từ 1/5/2027.", "Chờ giám đốc nhân sự", "compensation_change_propose", employee_code=mai, base_salary=42_000_000,
                allowance=1_000_000, effective_from="2027-05-01", reason="Đạt thử việc", _show=lambda r: "Đang chờ review")
    await t("cnb", "Tôi gõ nhầm số, rút yêu cầu đó.", "Người tạo tự rút, chưa ảnh hưởng gì", "change_request_cancel", request_id=q["request_id"], _show=lambda r: "Đã rút")
    q = await t("cnb", "Đề nghị lương chính thức cho Mai: 24.000.000, phụ cấp 1.000.000, từ 1/5/2027.", "Chờ giám đốc nhân sự", "compensation_change_propose", employee_code=mai, base_salary=24_000_000,
                allowance=1_000_000, effective_from="2027-05-01", reason="Đạt thử việc", _show=lambda r: "Đang chờ review")
    await t.approve3("lương chính thức của Mai", q)
    t.pay.append((D(2027, 5, 1), 24_000_000, 1_000_000))

    # ================= 6 =================
    t.begin("Nhân viên chính thức", "Người phụ thuộc, đổi tài khoản nhận lương, nghỉ phép, và lương có bảo hiểm, thuế luỹ tiến.")
    t.at(D(2027, 5, 10), 9)
    q = await t("mai", "Đăng ký con tôi, Nguyễn An, là người phụ thuộc từ tháng 6/2027.", "Chờ duyệt", "dependent_add_propose", full_name="Nguyễn An", relationship="con", from_month="2027-06",
                id_number="GKS-0099", reason="Con dưới 18 tuổi", _show=lambda r: "Đang chờ duyệt")
    await t("cnb", "Duyệt người phụ thuộc của Mai.", "Được giảm trừ từ tháng 6", "change_request_decide", request_id=q["request_id"], decision="approve", _show=lambda r: "Đã duyệt")
    dep = (await t("mai", "Tôi đang có những người phụ thuộc nào?", "Có con, từ tháng 6/2027", "dependent_list", _check=lambda r: "Nguyễn An" in str(r), _show=lambda r: "Nguyễn An, từ 06/2027"))
    await t("mai", "Mức giảm trừ thuế và tỷ lệ bảo hiểm đang áp dụng?", "Có căn cứ pháp lý kèm theo", "payroll_policy_get", _check=lambda r: r["policies"][0]["dependent_deduction"] == 6_200_000,
            _show=lambda r: f"Giảm trừ bản thân {dong(r['policies'][0]['personal_deduction'])}, mỗi người phụ thuộc {dong(r['policies'][0]['dependent_deduction'])}")
    q = await t("mai", "Đổi tài khoản nhận lương của tôi sang 20008888.", "Chưa đổi ngay, chờ giám đốc nhân sự", "employee_identity_propose", employee_code=mai, bank_name="Ngân hàng mẫu", bank_account="20008888",
                reason="Đổi ngân hàng", _show=lambda r: "Đang chờ giám đốc nhân sự duyệt")
    await t("giamdoc", "Tôi đã gọi cho Mai xác nhận. Duyệt đổi tài khoản.", "Kỳ sau trả vào tài khoản mới", "change_request_decide", request_id=q["request_id"], decision="approve", _show=lambda r: "Đã duyệt")
    await t.payroll(2027, 5, lambda x: x["ee_social"] > 0)
    t.at(D(2027, 5, 31), 9)
    lv = await t("mai", "Xin nghỉ phép từ 4/6 đến 9/6.", "4 ngày, không tính cuối tuần", "leave_request_create", leave_type="annual", start_date="2027-06-04", end_date="2027-06-09", reason="Về quê",
                 _check=lambda r: r["working_days"] == 4, _show=lambda r: f"{r['working_days']:g} ngày làm việc, đang chờ quản lý")
    await t("mai", "Tôi đổi ý, huỷ đơn đó.", "Đơn được huỷ", "leave_request_cancel", leave_id=lv["leave_id"], _show=lambda r: "Đã huỷ")
    lv = await t("mai", "Xin nghỉ phép từ 7/6 đến 9/6.", "3 ngày", "leave_request_create", leave_type="annual", start_date="2027-06-07", end_date="2027-06-09", reason="Về quê",
                 _show=lambda r: f"{r['working_days']:g} ngày làm việc, đang chờ quản lý")
    await t("truongkd", "Duyệt đơn nghỉ của Mai.", "Được duyệt", "leave_request_decide", leave_id=lv["leave_id"], decision="approve", _show=lambda r: "Đã duyệt")
    t.special |= {D(2027, 6, d): [] for d in (7, 8, 9)}

    # ================= 7 =================
    t.begin("Đánh giá định kỳ và nâng bậc", "Kết quả gom dần lên từng cấp, rồi làm cơ sở để đề xuất nâng bậc lương.")
    t.at(D(2027, 6, 14), 9)
    await t("giamdoc", "Mở kỳ đánh giá nửa đầu 2027.", "Mai được tham gia vì đã chính thức", "appraisal_open", cycle="2027-H1",
            _check=lambda r: r["participants"] == 8 and mai not in str(r["not_included"]), _show=lambda r: f"{r['participants']} người tham gia")
    await t("mai", "Tôi tự đánh giá loại A: vượt chỉ tiêu khách hàng mới.", "Ghi nhận, sửa được tới khi quản lý xếp loại", "appraisal_self", rating="A", comment="Vượt chỉ tiêu khách hàng mới", _show=lambda r: "Đã ghi")
    async with t.group("nvkd", "(Các đồng nghiệp khác) Tự đánh giá.", "7 người còn lại hoàn tất") as s:
        for u in ("nvkd", "nvkd2", "nvit", "hrkd", "cnb", "truongkd", "giamdoc"):
            await t.do(s, u, "appraisal_self", rating="B", comment="Hoàn thành công việc")
        s.actual = "Đã xong 7 người"
    await t.payroll(2027, 6, lambda x: (x["dependents"], x["paid_leave_days"], x["ee_social"] + x["ee_health"] + x["ee_unemployment"], x["tax"], x["net"]) == (1, 3, 2_625_000, 33_750, 22_341_250))
    t.at(D(2027, 6, 28), 9)
    await t.refused("giamdoc", "Xếp loại Mai loại A.", "Chỉ quản lý trực tiếp xếp loại", "appraisal_rate", "quản lý trực tiếp", employee_code=mai, rating="A", feedback="Tốt")
    async with t.group("truongkd", "Xếp loại Mai A, đề xuất nâng bậc; Bán B; Hàng A. Rồi nộp kết quả nhóm.", "Nộp được khi đã xếp loại hết nhóm") as s:
        await t.do(s, "truongkd", "appraisal_rate", employee_code=mai, rating="A", feedback="Vượt chỉ tiêu, phối hợp tốt.", internal_comment="Có thể giao nhóm nhỏ.", recommendation="raise_and_grade")
        await t.do(s, "truongkd", "appraisal_rate", employee_code=NVKD, rating="B", feedback="Hoàn thành tốt.")
        await t.do(s, "truongkd", "appraisal_rate", employee_code=HANG, rating="A", feedback="Dẫn dắt tốt.")
        r = await t.do(s, "truongkd", "appraisal_submit")
        s.actual = f"Đã nộp lên {r['sent_to']}"
    async with t.group("giamdoc", "Xem kết quả nhóm chị Trưởng. Trả lại, nhờ bổ sung nhận xét cho Bán.", "Nhóm mở lại, kèm lý do") as s:
        r = await t.do(s, "giamdoc", "appraisal_list", manager_code=MGR)
        t.ok(next(e for e in r["employees"] if mai in e["employee"])["rating"] == "A", str(r))
        await t.do(s, "giamdoc", "appraisal_return", manager_code=MGR, note="Bổ sung nhận xét cho Bán")
        s.actual = "Đã trả lại"
    async with t.group("truongkd", "Bổ sung nhận xét cho Bán rồi nộp lại.", "Nộp lại được") as s:
        await t.do(s, "truongkd", "appraisal_rate", employee_code=NVKD, rating="B", feedback="Hoàn thành tốt, cần chủ động hơn với khách hàng cũ.")
        await t.do(s, "truongkd", "appraisal_submit")
        s.actual = "Đã nộp lại"
    async with t.group("giamdoc", "Xếp loại B cho các quản lý và nhân viên trực thuộc tôi, rồi nộp.", "Gom cả nhóm cấp dưới") as s:
        for c in (MGR, "NV00005", "NV00006", "NV00007"):
            await t.do(s, "giamdoc", "appraisal_rate", employee_code=c, rating="B", feedback="Hoàn thành tốt.")
        r = await t.do(s, "giamdoc", "appraisal_submit")
        s.actual = f"Đã nộp lên {r['sent_to']}"
    async with t.group("tonggd", "Xếp loại B cho giám đốc nhân sự và nộp.", "Đủ kết quả toàn công ty") as s:
        await t.do(s, "tonggd", "appraisal_rate", employee_code=DIR, rating="B", feedback="Hoàn thành tốt.")
        await t.do(s, "tonggd", "appraisal_submit")
        s.actual = "Đã gom đủ, chờ giám đốc nhân sự review"
    await t("giamdoc", "Tiến độ đánh giá toàn công ty?", "3/3 quản lý đã nộp", "appraisal_progress", _check=lambda r: (r["managers_submitted"], r["managers_total"]) == (3, 3),
            _show=lambda r: f"{r['managers_submitted']}/{r['managers_total']} quản lý đã nộp")
    await t("giamdoc", "Đồng ý kết quả đánh giá toàn công ty.", "Chuyển tổng giám đốc", "appraisal_review", note="Nhất trí", _show=lambda r: "Đã review")
    t.at(D(2027, 7, 5), 9)
    await t("tonggd", "Duyệt kết quả đánh giá.", "Duyệt một lần cho cả công ty", "appraisal_approve", _show=lambda r: "Đã duyệt")
    await t("mai", "Kết quả đánh giá của tôi?", "Loại A kèm nhận xét, không thấy nhận xét nội bộ", "appraisal_my", _check=lambda r: r["appraisals"][0]["final_rating"] == "A" and "nhóm nhỏ" not in str(r),
            _show=lambda r: f"Loại {r['appraisals'][0]['final_rating']}: “{r['appraisals'][0]['final_feedback']}”")
    q = await t("cnb", "Đề nghị thang lương ngạch CV gồm 3 bậc: 24.000.000, 26.500.000, 29.000.000, từ 1/8/2027.", "Chờ giám đốc nhân sự", "pay_grade_propose", grade="CV", name="Chuyên viên",
                salaries=[24_000_000, 26_500_000, 29_000_000], effective_from="2027-08-01", reason="Ban hành thang lương", _show=lambda r: "Đang chờ review")
    await t.approve3("thang lương ngạch CV", q)
    await t("cnb", "Thang lương hiện có những bậc nào?", "Ngạch CV 3 bậc", "pay_grade_list", _check=lambda r: "CV" in str(r), _show=lambda r: "CV: 3 bậc, áp dụng từ 01/08/2027")
    await t("cnb", "Ai được đề xuất tăng lương, nâng bậc?", "Có Mai", "appraisal_raise_list", _check=lambda r: [x["employee"][:7] for x in r["recommendations"]] == [mai],
            _show=lambda r: f"{r['recommendations'][0]['employee']}: {r['recommendations'][0]['recommendation']}")
    await t.payroll(2027, 7)
    t.at(D(2027, 7, 26), 9)
    q = await t("cnb", "Đề nghị nâng Mai lên bậc 2 ngạch CV từ 1/8/2027, giữ phụ cấp 1.000.000.", "Lương 26.500.000 lấy theo thang; người duyệt thấy kèm loại A", "compensation_change_propose", employee_code=mai,
                grade="CV", step=2, allowance=1_000_000, effective_from="2027-08-01", reason="Loại A kỳ 2027-H1", _check=lambda r: r["base_salary"] == 26_500_000 and r["recent_appraisals"][0]["rating"] == "A",
                _show=lambda r: f"{dong(r['current']['base_salary'])} → {dong(r['base_salary'])}, kèm xếp loại {r['recent_appraisals'][0]['rating']}")
    await t.approve3("nâng bậc của Mai", q)
    t.pay.append((D(2027, 8, 1), 26_500_000, 1_000_000))

    # ================= 8 =================
    t.begin("Điều chuyển sang phòng mới", "Công ty lập phòng KD2 do Hàng phụ trách; Mai chuyển sang và đổi quản lý.")
    t.at(D(2027, 8, 9), 9)
    await t("giamdoc", "Tạo phòng Kinh doanh 2, mã KD2, thuộc khối Kinh doanh.", "Có đơn vị mới", "org_unit_save", code="KD2", name="Phòng Kinh doanh 2", parent_code="KD", _show=lambda r: "Đã tạo KD2")
    await t("giamdoc", "Cơ cấu tổ chức bây giờ thế nào?", "KD2 nằm dưới khối Kinh doanh", "org_unit_list", _check=lambda r: "KD2" in str(r), _show=lambda r: f"{len(r['units'])} đơn vị, có KD2")
    q = await t("truongkd", "Trình bổ nhiệm Hàng làm trưởng phòng KD2 từ 1/9/2027.", "6 tháng thử thách", "appointment_propose", employee_code=HANG, job_title="Trưởng phòng Kinh doanh 2", unit_code="KD2",
                effective_from="2027-09-01", reason="Lập phòng mới", _show=lambda r: "Đang chờ review")
    await t.approve3("bổ nhiệm Hàng", q)
    q = await t("truongkd", "Đề nghị chuyển Mai sang KD2 từ 16/8/2027.", "Chờ giám đốc nhân sự", "employee_transfer_propose", employee_code=mai, unit_code="KD2", effective_from="2027-08-16",
                reason="Bổ sung người cho phòng mới", _show=lambda r: "Đang chờ review")
    mv = await t.approve3("điều chuyển Mai từ 16/8", q)
    await t("tonggd", "Phòng mới chưa sẵn sàng, huỷ quyết định chuyển Mai ngày 16/8.", "Huỷ được khi chưa tới ngày hiệu lực", "personnel_move_cancel", move_id=mv["move_id"], note="Phòng mới chưa sẵn sàng", _show=lambda r: "Đã huỷ")
    q = await t("truongkd", "Đề nghị chuyển Mai sang KD2, báo cáo cho Hàng, từ 1/9/2027.", "Chờ giám đốc nhân sự", "employee_transfer_propose", employee_code=mai, unit_code="KD2", manager_code=HANG,
                effective_from="2027-09-01", reason="Bổ sung người cho phòng mới", _show=lambda r: "Đang chờ review")
    await t.approve3("điều chuyển Mai", q)
    q = await t("quyen1", "Gán vai trò quản lý cho Hàng từ 1/9/2027.", "Bổ nhiệm không tự cấp quyền; phải gán riêng", "role_assign_propose", username="nvkd2", role_code="MANAGER", valid_from="2027-09-01",
                reason="Được bổ nhiệm trưởng phòng KD2", _show=lambda r: "Đang chờ người duyệt quyền")
    await t("quyen2", "Duyệt vai trò quản lý cho Hàng.", "Có hiệu lực từ 1/9", "change_request_decide", request_id=q["request_id"], decision="approve", _show=lambda r: "Đã duyệt")
    await t("quyen1", "Hàng xem được lương của Mai không?", "Quản lý không có quyền xem lương", "access_check", username="nvkd2", permission="compensation.read", employee_code=mai, _check=lambda r: r["allowed"] is False,
            _show=lambda r: "Không")
    await t.payroll(2027, 8)
    t.at(D(2027, 8, 31), 9)
    await t("mai", "Tôi đang ở phòng nào?", "Trước ngày hiệu lực vẫn ở KD1", "employee_get", _check=lambda r: r["unit_code"] == "KD1", _show=lambda r: f"{r['unit_code']}, quản lý {r['manager']}")
    t.at(D(2027, 9, 1), 9)
    await t("mai", "Còn hôm nay?", "Tự chuyển sang KD2, quản lý là Hàng", "employee_get", _check=lambda r: r["unit_code"] == "KD2" and HANG in r["manager"], _show=lambda r: f"{r['unit_code']}, quản lý {r['manager']}")
    await t("nvkd2", "Đội tôi có những ai?", "Quản lý mới thấy Mai", "employee_search", _check=lambda r: mai in [e["code"] for e in r["employees"]], _show=lambda r: "Có Mai trong đội")
    await t("nvkd", "Tìm Mai giúp tôi.", "Đồng nghiệp phòng cũ không còn thấy hồ sơ", "employee_search", query="Mai", _check=lambda r: not r["employees"], _show=lambda r: "Không tìm thấy")
    await t.payroll(2027, 9, lambda x: (x["holiday_days"], x["gross"], x["tax"], x["net"]) == (2, 27_500_000, 145_625, 24_466_875))

    # ================= 9 =================
    t.begin("Bổ nhiệm và thử thách 6 tháng", "Mai lên trưởng nhóm, nhận phụ cấp chức vụ, làm một tuần ca sớm và qua thử thách.")
    t.at(D(2027, 9, 27), 9)
    q = await t("nvkd2", "Trình bổ nhiệm Mai làm trưởng nhóm khách hàng doanh nghiệp từ 1/10/2027.", "Chờ giám đốc nhân sự", "appointment_propose", employee_code=mai, job_title="Trưởng nhóm khách hàng doanh nghiệp",
                effective_from="2027-10-01", reason="Kết quả tốt, loại A", _show=lambda r: "Đang chờ review")
    await t.approve3("bổ nhiệm Mai", q)
    q = await t("cnb", "Đề nghị phụ cấp chức vụ 2.000.000 cho Mai từ 1/10/2027, tổng phụ cấp 3.000.000, giữ bậc 2.", "Chờ giám đốc nhân sự", "compensation_change_propose", employee_code=mai, grade="CV", step=2,
                allowance=3_000_000, position_allowance=2_000_000, effective_from="2027-10-01", reason="Bổ nhiệm trưởng nhóm", _show=lambda r: "Đang chờ review")
    await t.approve3("phụ cấp chức vụ của Mai", q)
    t.pay.append((D(2027, 10, 1), 26_500_000, 3_000_000))
    t.at(D(2027, 10, 11), 9)
    await t("cnb", "Tạo ca sớm 6:00–15:00, nghỉ trưa 11:00–12:00, thứ hai đến thứ sáu.", "Có ca mới", "shift_create", shift_code="CASOM", name="Ca sớm", start_time="06:00", end_time="15:00", break_start="11:00", break_end="12:00",
            work_days=[1, 2, 3, 4, 5], _show=lambda r: "Đã tạo ca sớm")
    await t("cnb", "Đang có những ca nào?", "Ca hành chính mặc định và ca sớm", "shift_list", _check=lambda r: len(r["shifts"]) == 2, _show=lambda r: "; ".join(x["name"] for x in r["shifts"]))
    await t("cnb", "Phân ca sớm cho Mai từ 11/10 đến 15/10.", "Hết tuần tự về ca mặc định", "shift_assign", employee_code=mai, shift_code="CASOM", valid_from="2027-10-11", valid_to="2027-10-15", _show=lambda r: "Đã phân ca")
    t.special |= {D(2027, 10, d): ["05:55", "15:05"] for d in range(11, 16)}
    await t.payroll(2027, 10)
    t.at(D(2027, 11, 8), 9)
    await t("quyen1", "Mai báo mất máy tính. Khoá tài khoản của Mai ngay.", "Có hiệu lực tức thì, không cần chờ duyệt", "access_user_status_set", username="mai", status="locked", _show=lambda r: "Đã khoá")
    await t.refused("mai", "Tôi là ai?", "Tài khoản bị khoá thì không vào được", "whoami", "chưa được cấp quyền")
    await t("quyen1", "Mai đã có máy mới, mở lại tài khoản.", "Dùng lại được", "access_user_status_set", username="mai", status="active", _show=lambda r: "Đã mở")
    await t.payroll(2027, 11)
    t.at(D(2027, 12, 1), 9)
    await t.refused("nvkd2", "Trình kết quả thử thách của Mai: đạt.", "Chưa tới 30 ngày cuối thì chưa trình được", "appointment_result_propose", "trình kết quả đạt từ ngày", employee_code=mai, result="confirm",
                    feedback="Làm tốt", reason="Đạt yêu cầu")
    await t.refused("mai", "Xin nghỉ phép từ 30/12/2027 đến 4/1/2028.", "Đơn qua hai năm phải tách đôi", "leave_request_create", "tách thành hai đơn", leave_type="annual", start_date="2027-12-30", end_date="2028-01-04")
    async with t.group("giamdoc", "Khai báo các ngày lễ năm 2028.", "Sẵn sàng trước năm mới") as s:
        for d, n in HOLIDAYS[2028].items():
            await t.do(s, "giamdoc", "holiday_set", day=str(d), name=n)
        s.actual = f"Đã khai {len(HOLIDAYS[2028])} ngày (lịch giả định)"
    await t.payroll(2027, 12)
    t.at(D(2028, 1, 4), 9)
    await t("mai", "Năm nay tôi có bao nhiêu ngày phép?", "12 ngày; phép năm cũ không cộng dồn", "leave_balance", _check=lambda r: next(b for b in r["balances"] if b["leave_type"] == "annual")["remaining"] == 12,
            _show=lambda r: "12 ngày phép năm 2028")
    await t("giamdoc", "Thưởng Mai 2 ngày phép: đặt quỹ phép năm 2028 là 14 ngày.", "Thay cho công thức chung, chỉ riêng năm này", "leave_entitlement_set", employee_code=mai, leave_type="annual", year=2028, days=14,
            _show=lambda r: f"Quỹ phép 2028 của Mai: {float(r['entitled']):g} ngày")
    await t.payroll(2028, 1)
    t.at(D(2028, 2, 14), 9)
    q = await t("truongkd", "Trình kết quả thử thách của Hàng: đạt.", "Chờ giám đốc nhân sự", "appointment_result_propose", employee_code=HANG, result="confirm", feedback="Phòng mới vận hành ổn định.", reason="Đạt yêu cầu",
                _show=lambda r: "Đang chờ review")
    await t.approve3("kết quả thử thách của Hàng", q)
    await t.payroll(2028, 2)
    t.at(D(2028, 3, 6), 9)
    await t("nvkd2", "Tôi có việc gì cần xử lý?", "Nhắc trình kết quả thử thách của Mai", "my_task_list", _check=lambda r: any(mai in str(a) for a in r["personnel_actions"]), _show=lambda r: "Có nhắc: thử thách của Mai sắp hết hạn")
    q = await t("nvkd2", "Trình kết quả thử thách của Mai: đạt.", "Chờ giám đốc nhân sự", "appointment_result_propose", employee_code=mai, result="confirm", feedback="Nhóm đạt chỉ tiêu cả hai quý.", reason="Đạt yêu cầu",
                _show=lambda r: "Đang chờ review")
    await t.approve3("kết quả thử thách của Mai", q)
    await t("mai", "Các quyết định về vị trí của tôi?", "Một điều chuyển bị huỷ, một điều chuyển đã xong, một bổ nhiệm đã xác nhận", "personnel_move_list", _check=lambda r: {m["status"] for m in r["moves"]} == {"cancelled", "done", "confirmed"},
            _show=lambda r: f"{len(r['moves'])} quyết định: huỷ, xong, đã xác nhận")
    await t.payroll(2028, 3)
    t.at(D(2028, 4, 3), 9)
    lv = await t("mai", "Xin nghỉ phép 12/4 và 13/4/2028.", "2 ngày, gửi cho quản lý mới", "leave_request_create", leave_type="annual", start_date="2028-04-12", end_date="2028-04-13", reason="Việc gia đình", _show=lambda r: "2 ngày, đang chờ quản lý")
    await t("nvkd2", "Duyệt đơn nghỉ của Mai.", "Được duyệt", "leave_request_decide", leave_id=lv["leave_id"], decision="approve", _show=lambda r: "Đã duyệt")
    t.special |= {D(2028, 4, d): [] for d in (12, 13)}
    await t.payroll(2028, 4)

    # ================= 10 =================
    t.begin("Nghỉ việc và bàn giao", "Mai nộp đơn đúng thời hạn báo trước, ba bên nhận bàn giao, tài khoản tự khoá sau ngày cuối.")
    t.at(D(2028, 5, 8), 9)
    did = dep["dependents"][0]["dependent_id"]
    q = await t("mai", "Từ tháng 5/2028 chồng tôi đăng ký giảm trừ cho con, kết thúc phần của tôi sau tháng 4.", "Chờ duyệt", "dependent_end_propose", dependent_id=did, to_month="2028-04", reason="Chuyển người đăng ký",
                _show=lambda r: "Đang chờ duyệt")
    await t("cnb", "Duyệt kết thúc giảm trừ của Mai.", "Từ tháng 5 không còn giảm trừ", "change_request_decide", request_id=q["request_id"], decision="approve", _show=lambda r: "Đã duyệt")
    await t("mai", "Tôi muốn nghỉ việc, ngày làm cuối 31/5/2028.", "Vẫn nhận đơn nhưng cảnh báo chưa đủ 45 ngày", "resignation_submit", last_day="2028-05-31", reason="Chuyển nơi ở", _check=lambda r: "sớm nhất" in r["warning"], _show=lambda r: r["warning"].split(";")[0].split(". ")[0])
    await t("mai", "Vậy rút đơn đó.", "Rút được khi chưa duyệt", "resignation_withdraw", _show=lambda r: "Đã rút đơn")
    await t("mai", "Nộp lại, ngày làm cuối 30/6/2028.", "Đủ thời gian báo trước, không cảnh báo", "resignation_submit", last_day="2028-06-30", reason="Chuyển nơi ở", _check=lambda r: "warning" not in r, _show=lambda r: "Đã nộp, chờ quản lý xác nhận")
    q = await t("nvkd2", "Xác nhận đơn nghỉ của Mai. Ý kiến: tiếc vì là người giỏi, nên mời quay lại.", "Chuyển giám đốc nhân sự", "resignation_confirm", employee_code=mai, comment="Người giỏi, nên mời quay lại", _show=lambda r: "Đã xác nhận")
    await t("mai", "Đơn nghỉ của tôi tới đâu rồi?", "Không thấy ý kiến của quản lý", "offboarding_get", _check=lambda r: "quay lại" not in str(r), _show=lambda r: "Quản lý đã xác nhận, chờ giám đốc nhân sự")
    await t.approve3("đơn nghỉ việc của Mai", q)
    await t.payroll(2028, 5)
    # 29,5tr - bảo hiểm 3.097.500 - giảm trừ bản thân 15,5tr = 10.902.500 chịu thuế: 10tr x 5% + 902.500 x 10%
    await t.payroll(2028, 6, lambda x: (x["dependents"], x["tax"], x["net"]) == (0, 590_250, 25_812_250))
    t.at(D(2028, 6, 26), 9)
    await t("hrkd", "Thêm mục bàn giao: laptop của Mai.", "Có thêm mục tài sản", "offboarding_item_add", employee_code=mai, category="asset", title="Laptop và thẻ ra vào", _show=lambda r: "Đã thêm")
    t.at(D(2028, 6, 30), 15)
    async with t.group("hrkd", "Mai đã trả laptop, thẻ và các tài sản khác.", "Nhân sự xác nhận phần tài sản") as s:
        items = (await t.do(s, "hrkd", "offboarding_get", employee_code=mai))["offboarding"]["items"]
        for i in [i for i in items if i["category"] == "asset"]:
            await t.do(s, "hrkd", "offboarding_item_update", item_id=i["item_id"], status="done")
        s.actual = f"Đã nhận {len([i for i in items if i['category'] == 'asset'])} mục tài sản"
    item = {i["category"]: i["item_id"] for i in items}
    await t.refused("mai", "Đánh dấu tôi đã bàn giao công việc.", "Người nghỉ không tự xác nhận bàn giao", "offboarding_item_update", "không có quyền", item_id=item["work"], status="done")
    await t("nvkd2", "Mai đã bàn giao khách hàng cho tôi.", "Quản lý xác nhận phần công việc", "offboarding_item_update", item_id=item["work"], status="done", _show=lambda r: "Đã xác nhận")
    await t("cnb", "Mai không còn công nợ.", "Chuyên viên lương xác nhận phần công nợ", "offboarding_item_update", item_id=item["debt"], status="done", _show=lambda r: "Đã xác nhận")
    await t("giamdoc", "Ai đang bàn giao, xong tới đâu?", "Mai xong 4/4 mục", "offboarding_list", only_open=False, _check=lambda r: next(x for x in r["handovers"] if mai in x["employee"])["done"] == 4, _show=lambda r: "Mai: 4/4 mục, không vướng")
    await t("mai", "Tôi còn việc gì không?", "Ngày cuối vẫn vào được", "offboarding_get", _check=lambda r: r["offboarding"]["all_done"], _show=lambda r: "Đã bàn giao xong")
    t.at(D(2028, 7, 1), 9)
    await t.refused("mai", "Cho tôi xem phiếu lương.", "Sau ngày làm cuối, tài khoản tự mất quyền", "payslip_get", "chưa được cấp quyền")

    # ================= 11 =================
    t.begin("Quyết toán và kiểm tra lại", "Trả hết tiền trong 14 ngày làm việc, tách khỏi bảng lương tháng; kiểm toán và IT Admin đối chiếu.")
    t.at(D(2028, 7, 3), 7)
    await t.sync(D(2028, 6, 19), D(2028, 6, 30))
    t.at(D(2028, 7, 3), 9)
    a = dict(employee_code=mai)
    wages, std = t.gross(2028, 7)
    # Tiền phép chưa nghỉ: theo lương tháng trước liền kề tháng thôi việc, chia cho ngày công chuẩn của tháng đó
    may = sum(1 for d in days(D(2028, 5, 1), D(2028, 5, 31)) if d.isoweekday() < 6)
    leave_pay = round((26_500_000 + 3_000_000) * 5 / may)
    r = await t("cnb", "Tính quyết toán nghỉ việc cho Mai.", f"Lương 19/6–30/6 là {dong(wages)}; 5 ngày phép chưa nghỉ (nửa năm được 7, đã nghỉ 2) là {dong(leave_pay)}; hạn trả 20/07/2028", "settlement_calculate", **a,
                _check=lambda r: abs(r["wages"]["gross"] - wages) <= 2 and r["leave_days"] == 5 and abs(r["leave_pay"] - leave_pay) <= 1 and r["due_by"] == "2028-07-20" and not r["blockers"],
                _show=lambda r: f"Lương {dong(r['wages']['gross'])}, tiền phép {r['leave_days']:g} ngày {dong(r['leave_pay'])}, thực nhận {dong(r['net_total'])}, hạn {vn(r['due_by'])}")
    net = r["net_total"]
    await t("cnb", "Trình quyết toán của Mai.", "Chờ giám đốc nhân sự", "settlement_submit", **a, _show=lambda r: "Đã trình")
    await t("giamdoc", "Đồng ý quyết toán của Mai.", "Chuyển tổng giám đốc", "settlement_review", decision="endorse", **a, _show=lambda r: "Đã review")
    await t("tonggd", "Duyệt quyết toán của Mai.", "Được duyệt", "settlement_approve", decision="approve", **a, _check=lambda r: r["status"] == "approved", _show=lambda r: "Đã duyệt")
    t.at(D(2028, 7, 5), 15)
    await t("cnb", "Chuyển tiền cho Mai vào tài khoản nào?", "Tài khoản mới 20008888", "settlement_get", **a, _check=lambda r: r["pay_to"]["bank_account"] == "20008888", _show=lambda r: f"{r['pay_to']['bank_account']}, số tiền {dong(r['net_total'])}")
    await t("cnb", "Đã chuyển quyết toán hôm nay.", "Trước hạn", "settlement_mark_paid", paid_on="2028-07-05", **a, _check=lambda r: r["status"] == "paid", _show=lambda r: "Đã ghi nhận trả ngày 05/07/2028")
    await t.payroll(2028, 7, lambda r: r["separate_settlements"] == {"employees": 1, "net": net}, people=8)
    await t("giamdoc", "Số nhân sự theo từng đơn vị?", "KD2 chỉ còn Hàng", "hr_report", kind="headcount", _check=lambda r: next(x["headcount"] for x in r["rows"] if x["unit_code"] == "KD2") == 1,
            _show=lambda r: "; ".join(f"{x['unit_code']}: {x['headcount']}" for x in r["rows"]))
    await t("quyen1", "Tài khoản của Mai còn quyền gì?", "Không còn quyền nào có hiệu lực", "access_user_get", username="mai", _check=lambda r: r["effective_grants_today"] == [], _show=lambda r: "Không còn quyền hiệu lực")
    await t("kiemtoan", "Có những vai trò nào, ai đang giữ?", "Đủ 12 vai trò", "role_list", _check=lambda r: len(r["roles"]) == 12 and "SYSTEM_ADMIN" in [x["code"] for x in r["roles"]], _show=lambda r: f"{len(r['roles'])} vai trò")
    await t("kiemtoan", "Liệt kê các tài khoản.", "Có tài khoản của Mai kèm vai trò", "access_user_list", _check=lambda r: "mai" in [u["username"] for u in r["users"]], _show=lambda r: f"{len(r['users'])} tài khoản")
    await t("kiemtoan", "Những lần Mai bị từ chối?", "Đủ các lần trong kịch bản, giá trị nhạy cảm được che", "audit_search", username="mai", outcome="denied", limit=100,
            _check=lambda r: any(e["tool"] == "payroll_get" for e in r["entries"]) and "20008888" not in str(r), _show=lambda r: f"{len(r['entries'])} lần bị từ chối vì thiếu quyền")
    await t("kiemtoan", "Ai đã xem hoặc xử lý quyết toán nghỉ việc?", "Chỉ đúng ba người có trách nhiệm", "audit_search", since="2028-07-01T00:00:00+07:00", limit=100,
            _check=lambda r: {e["external_id"].removeprefix("demo-") for e in r["entries"] if e["tool"].startswith("settlement_")} == {"cnb", "giamdoc", "tonggd"}, _show=lambda r: "Chuyên viên lương, giám đốc nhân sự, tổng giám đốc")
    await t.refused("kiemtoan", "Cho tôi xem hồ sơ của Mai.", "Kiểm toán xem nhật ký, không xem hồ sơ", "employee_get", "không có quyền", **a)
    async with t.group("vanhanh", "(Mở màn hình vận hành) Xem lại số nhân sự.", "Còn 8 người") as s:
        o = await st.dashboard()
        t.ok(o["people"]["total"] == 8, str(o["people"]))
        s.tools.append("màn hình vận hành")
        s.actual = f"{o['people']['total']} người"
