"""Danh mục tool cho Claude. Chỉ khai báo giao tiếp; quy tắc nằm ở hrm.domain."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from hrm.domain import access, appraisal, attendance, changes, employees, imports, leave, moves, offboarding, onboarding, org, overtime, payroll, probation, settlement
from hrm.domain.context import Session
from hrm.integrations.attendance_source import AttendanceSource

from .gateway import HrServer

EmpCode = Annotated[str, Field(description="Mã nhân viên, ví dụ NV00012. Chưa biết mã thì gọi employee_search trước.")]
MyOrEmp = Annotated[str | None, Field(description="Mã nhân viên; bỏ trống = chính người dùng đang đăng nhập.")]
UnitCode = Annotated[str, Field(description="Mã đơn vị, xem org_unit_list.")]
Reason = Annotated[str, Field(min_length=3, max_length=1000, description="Lý do nghiệp vụ do người dùng nêu; không tự bịa.")]
Limit = Annotated[int, Field(ge=1, le=100)]
Decision = Literal["approve", "reject"]
Year = Annotated[int, Field(ge=2000, le=2100)]
Month = Annotated[int, Field(ge=1, le=12)]
Cycle = Annotated[str | None, Field(pattern=r"^20\d\d-H[12]$", description="Kỳ đánh giá, ví dụ 2026-H2 (nửa cuối 2026); bỏ trống = kỳ mới nhất")]
Rating = Literal["A", "B", "C"]
YearMonth = Annotated[str, Field(pattern=r"^20\d\d-(0[1-9]|1[0-2])$", description="Dạng YYYY-MM")]
Successor = Annotated[str | None, Field(description="Mã người tiếp nhận đội nếu người nghỉ đang quản lý người khác; bỏ trống = quản lý cấp trên của người nghỉ")]
Money = Annotated[Decimal, Field(gt=0, max_digits=18)]
Text = Annotated[str, Field(min_length=1, max_length=300)]
OptText = Annotated[str | None, Field(min_length=1, max_length=300)]
ImportKind = Annotated[Literal["employees", "salaries"], Field(description="employees: hồ sơ, định danh, hợp đồng; salaries: lương, phụ cấp")]
Status = Literal["pending", "approved", "rejected", "cancelled"]


class Grant(BaseModel):
    permission: str = Field(description="Mã quyền trong role_list")
    scope: Literal["SELF", "REPORTS", "UNIT", "COMPANY"]


class TemplateTask(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str | None = Field(None, max_length=1000)
    assignee: Literal["employee", "manager", "hr", "unit"] = Field(
        description="employee: chính nhân viên mới; manager: quản lý trực tiếp; hr: nhân sự phụ trách; unit: bất kỳ ai trong đơn vị unit_code")
    unit_code: str | None = Field(None, description="Chỉ dùng khi assignee = unit")
    due_offset_days: int = Field(ge=-90, le=365, description="Số ngày lịch so với ngày vào làm; âm = trước ngày vào làm")
    required: bool = True


class GoalResult(BaseModel):
    goal: str = Field(description="Nguyên văn mục tiêu, lấy từ probation_get")
    result: Literal["met", "partly_met", "not_met"]
    comment: str | None = Field(None, max_length=1000)


def _first(ym: str) -> date:
    return date.fromisoformat(f"{ym}-01")


def _set(**kw):
    return {k: v for k, v in kw.items() if v is not None}


def register(m: HrServer, attendance_source: AttendanceSource | None = None) -> None:
    # ---------- Chung ----------
    @m.hr_tool("whoami", "Tôi là ai, có quyền gì", read=True)
    async def whoami(s: Session):
        """Cho biết người dùng đang đăng nhập, vai trò, quyền và phạm vi dữ liệu. Dùng khi hỏi "tôi làm được gì" hoặc khi bị từ chối."""
        me = await s.one("SELECT hr.employee_label(%s) AS e", s.employee_id)
        return {"username": s.username, "display_name": s.display_name, "employee": me["e"],
                "roles": sorted({g["role_code"] for g in s.grants}),
                "grants": sorted({f"{g['permission']}:{g['scope']}" for g in s.grants}),
                "today": s.today}

    # ---------- Tổ chức ----------
    @m.hr_tool("org_unit_list", "Xem cơ cấu tổ chức", "org.read", read=True)
    async def org_unit_list(s: Session):
        """Liệt kê mọi đơn vị kèm đơn vị cha."""
        return {"units": await org.list_units(s)}

    @m.hr_tool("org_unit_save", "Tạo hoặc đổi tên đơn vị", "org.write")
    async def org_unit_save(s: Session, code: UnitCode, name: Text,
                            parent_code: Annotated[str | None, Field(description="Chỉ dùng khi tạo mới")] = None):
        """Tạo đơn vị mới, hoặc đổi tên đơn vị đã có. Đổi đơn vị cha phải dùng org_unit_move_propose."""
        return await org.save_unit(s, code, name, parent_code)

    @m.hr_tool("org_unit_move_propose", "Đề nghị chuyển đơn vị cha", "org.write")
    async def org_unit_move_propose(s: Session, unit_code: UnitCode, new_parent_code: UnitCode, reason: Reason):
        """Đề nghị chuyển một đơn vị về đơn vị cha khác. Cần người khác duyệt vì làm thay đổi phạm vi dữ liệu."""
        return await org.propose_move(s, unit_code, new_parent_code, reason)

    # ---------- Nhân viên ----------
    @m.hr_tool("employee_search", "Tìm nhân viên", "employee.read", read=True)
    async def employee_search(s: Session,
                              query: Annotated[str | None, Field(description="Một phần họ tên, mã, chức danh hoặc email")] = None,
                              unit_code: Annotated[str | None, Field(description="Lọc theo đơn vị, gồm đơn vị con")] = None,
                              include_terminated: bool = False, limit: Limit = 20, offset: Annotated[int, Field(ge=0)] = 0):
        """Tìm nhân viên theo thông tin cơ bản. Chỉ trả người trong phạm vi được xem, nên không thấy không có nghĩa là không tồn tại."""
        return await employees.search(s, query, unit_code, include_terminated, limit, offset)

    @m.hr_tool("employee_get", "Xem hồ sơ nhân viên", "employee.read", read=True)
    async def employee_get(s: Session, employee_code: MyOrEmp = None,
                           include: Annotated[list[Literal["personal", "identity", "contracts", "compensation"]], Field(
                               description="Nhóm dữ liệu nhạy cảm cần thêm. Chỉ lấy nhóm mà câu hỏi thực sự cần.")] = []):
        """Xem hồ sơ một nhân viên. Nhóm không được phép xem nằm trong withheld_no_permission; giá trị null là chưa có dữ liệu."""
        return await employees.get(s, employee_code, include)

    @m.hr_tool("employee_create", "Tạo hồ sơ nhân viên", "employee.create")
    async def employee_create(s: Session, full_name: Text, job_title: Text, unit_code: UnitCode, hire_date: date,
                              work_email: OptText = None, manager_code: OptText = None, date_of_birth: date | None = None,
                              gender: OptText = None, phone: OptText = None, personal_email: OptText = None, address: OptText = None):
        """Tạo hồ sơ nhân viên mới; mã được cấp tự động. Lương, định danh và tài khoản đăng nhập được đề nghị riêng sau đó.
        Tiếp theo nên gọi onboarding_start để giao việc cho các bên."""
        return await employees.create(s, full_name, job_title, unit_code, hire_date, work_email, manager_code, _set(
            date_of_birth=date_of_birth, gender=gender, phone=phone, personal_email=personal_email, address=address))

    @m.hr_tool("employee_update", "Sửa hồ sơ nhân viên", "employee.write", "employee.personal.write", destructive=True)
    async def employee_update(s: Session, employee_code: EmpCode, full_name: OptText = None, work_email: OptText = None,
                              date_of_birth: date | None = None, gender: OptText = None,
                              phone: OptText = None, personal_email: OptText = None, address: OptText = None):
        """Sửa thông tin cơ bản hoặc cá nhân; chỉ truyền trường cần đổi. Có hiệu lực ngay.
        Chức danh, đơn vị, quản lý chỉ đổi qua employee_transfer_propose hoặc appointment_propose."""
        return await employees.update(s, employee_code, _set(full_name=full_name, work_email=work_email), _set(
            date_of_birth=date_of_birth, gender=gender, phone=phone, personal_email=personal_email, address=address))

    @m.hr_tool("employee_identity_propose", "Đề nghị sửa định danh, ngân hàng", "employee.identity.propose")
    async def employee_identity_propose(s: Session, employee_code: EmpCode, reason: Reason, national_id: OptText = None,
                                        tax_code: OptText = None, social_insurance_no: OptText = None,
                                        bank_name: OptText = None, bank_account: OptText = None):
        """Đề nghị sửa CCCD, mã số thuế, số BHXH hoặc tài khoản nhận lương. Cần người khác duyệt."""
        return await employees.propose_identity(s, employee_code, _set(
            national_id=national_id, tax_code=tax_code, social_insurance_no=social_insurance_no,
            bank_name=bank_name, bank_account=bank_account), reason)

    @m.hr_tool("employee_transfer_propose", "Đề nghị điều chuyển", "employee.transfer.propose")
    async def employee_transfer_propose(s: Session, employee_code: EmpCode, reason: Reason, unit_code: OptText = None,
                                        manager_code: Annotated[str | None, Field(description="Quản lý trực tiếp mới")] = None, job_title: OptText = None,
                                        effective_from: Annotated[date | None, Field(description="Mặc định: hiệu lực ngay khi duyệt")] = None):
        """Quản lý TRỰC TIẾP trình đổi đơn vị, quản lý hoặc chức danh; giám đốc nhân sự review, tổng giám đốc duyệt.
        Lên chức quản lý thì dùng appointment_propose vì có thời gian thử thách."""
        return await moves.propose_transfer(s, employee_code, unit_code, manager_code, job_title, effective_from, reason)

    @m.hr_tool("employee_termination_propose", "Đề nghị cho nghỉ việc", "employee.terminate.propose")
    async def employee_termination_propose(s: Session, employee_code: EmpCode, last_day: date, reason: Reason, successor_code: Successor = None):
        """Nhân sự đề nghị khi CÔNG TY cho nghỉ (hết hợp đồng, không đạt thử việc, thoả thuận), hoặc sửa ngày nghỉ đã duyệt. Giám đốc nhân sự review, tổng giám đốc duyệt.
        Nhân viên tự xin nghỉ thì chính họ dùng resignation_submit. Sau ngày làm việc cuối, tài khoản tự mất quyền truy cập."""
        return await offboarding.propose_termination(s, employee_code, last_day, successor_code, reason)

    @m.hr_tool("contract_add", "Thêm hợp đồng lao động", "contract.write")
    async def contract_add(s: Session, employee_code: EmpCode, contract_no: Text,
                           contract_type: Literal["probation", "fixed_term", "indefinite"], start_date: date,
                           end_date: Annotated[date | None, Field(description="Bắt buộc trừ khi indefinite")] = None):
        """Ghi nhận hợp đồng đã ký. Hợp đồng thử việc tối đa 2 tháng."""
        return await employees.add_contract(s, employee_code, contract_no, contract_type, start_date, end_date)

    @m.hr_tool("compensation_change_propose", "Đề nghị thay đổi lương", "compensation.propose")
    async def compensation_change_propose(
            s: Session, employee_code: EmpCode,
            allowance: Annotated[Decimal, Field(ge=0, description="TỔNG phụ cấp mới gồm cả phụ cấp chức vụ, VND/tháng; thay thế mức cũ")],
            effective_from: date, reason: Reason,
            base_salary: Annotated[Decimal | None, Field(ge=0, description="Lương cơ bản mới, VND/tháng; bỏ trống nếu xếp theo ngạch, bậc")] = None,
            grade: Annotated[str | None, Field(description="Mã ngạch trong pay_grade_list; đi cùng step")] = None,
            step: Annotated[int | None, Field(ge=1, le=30, description="Bậc; lương cơ bản lấy theo thang")] = None,
            position_allowance: Annotated[Decimal | None, Field(ge=0, description="Phần phụ cấp chức vụ trong tổng phụ cấp; bỏ trống = giữ mức hiện tại")] = None):
        """Đề nghị tăng lương, tăng bậc hoặc đổi phụ cấp; giám đốc nhân sự review, tổng giám đốc duyệt.
        Đọc lại đủ số tiền và ngày hiệu lực cho người dùng xác nhận trước khi gọi."""
        return await employees.propose_compensation(s, employee_code, base_salary, grade, step, allowance, position_allowance, effective_from, reason)

    @m.hr_tool("hr_report", "Báo cáo nhân sự", "report.read", read=True)
    async def hr_report(s: Session, kind: Literal["headcount", "payroll_cost", "contracts_expiring"],
                        within_days: Annotated[int, Field(ge=1, le=365, description="Chỉ cho contracts_expiring")] = 60):
        """Số liệu tổng hợp theo đơn vị, chỉ tính nhân viên trong phạm vi người dùng; hãy nêu rõ giới hạn này khi trình bày."""
        return await employees.report(s, kind, within_days)

    # ---------- Chặng 1: tiếp nhận ----------
    @m.hr_tool("my_task_list", "Việc của tôi", "task.work", "onboarding.manage", "probation.submit",
               "probation.review", "probation.approve", "overtime.review", "overtime.approve",
               "payroll.prepare", "payroll.review", "payroll.approve", "payroll.pay",
               "attendance.correct.propose", "attendance.correct.approve",
               "appraisal.self", "appraisal.rate", "appraisal.review", "appraisal.approve",
               "employee.transfer.propose", "employee.transfer.review", "employee.transfer.approve",
               "compensation.propose", "compensation.review", "compensation.approve", "payscale.review", "payscale.approve",
               "employee.terminate.review", "employee.terminate.approve", "resignation.confirm",
               "offboarding.asset", "offboarding.work", "offboarding.debt", read=True)
    async def my_task_list(s: Session, limit: Limit = 50):
        """Việc đang chờ người dùng. tasks: việc tiếp nhận nhân viên (của chính họ, với tư cách quản lý, nhân sự, hoặc của đơn vị họ).
        probation_actions: bước đánh giá thử việc đang chờ họ. overtime_actions: yêu cầu làm thêm giờ chờ họ review/duyệt.
        attendance_actions: ngày công của họ cần giải trình hoặc nghỉ bù, và giải trình chờ họ duyệt.
        appraisal_actions: việc về đánh giá định kỳ.
        personnel_actions: đề nghị lương, thang lương, điều chuyển, bổ nhiệm, nghỉ việc chờ họ review/duyệt; thử thách sắp hết hạn cần trình kết quả.
        offboarding_actions: đơn nghỉ việc chờ họ xác nhận, mục bàn giao họ phụ trách, quyết toán chờ họ xử lý kèm hạn.
        payroll_actions: việc về bảng lương kèm hạn trả lương.
        Đơn nghỉ và các yêu cầu thay đổi khác nằm ở leave_request_list và change_request_list."""
        return {"tasks": await onboarding.my_tasks(s, limit), "probation_actions": await probation.my_actions(s),
                "overtime_actions": await overtime.my_actions(s), "payroll_actions": await payroll.my_actions(s),
                "attendance_actions": await attendance.my_actions(s),
                "appraisal_actions": await appraisal.my_actions(s),
                "personnel_actions": await moves.my_actions(s),
                "offboarding_actions": await offboarding.my_actions(s) + await settlement.my_actions(s)}

    @m.hr_tool("task_complete", "Hoàn thành công việc", "task.work", "onboarding.manage")
    async def task_complete(s: Session, task_id: int, note: OptText = None):
        """Đánh dấu một việc đã xong. Chỉ gọi khi người dùng nói việc đã thực sự được làm."""
        return await onboarding.complete_task(s, task_id, note)

    @m.hr_tool("onboarding_start", "Bắt đầu tiếp nhận nhân viên", "onboarding.manage")
    async def onboarding_start(s: Session, employee_code: EmpCode, template_code: Text = "CHUAN"):
        """Tạo checklist tiếp nhận từ mẫu và giao việc cho nhân viên, quản lý, nhân sự và đơn vị liên quan. Hạn tính từ ngày vào làm."""
        return await onboarding.start(s, employee_code, template_code)

    @m.hr_tool("onboarding_get", "Xem tiến độ tiếp nhận", "onboarding.read", read=True)
    async def onboarding_get(s: Session, employee_code: MyOrEmp = None):
        """Checklist của một người và record_readiness: từng phần hồ sơ đã có (true) hay còn thiếu (false), không kèm giá trị."""
        return await onboarding.get(s, employee_code)

    @m.hr_tool("onboarding_list", "Danh sách đang tiếp nhận", "onboarding.read", read=True)
    async def onboarding_list(s: Session, status: Literal["in_progress", "completed", "cancelled"] = "in_progress", limit: Limit = 50):
        """Tiến độ tiếp nhận của mọi người trong phạm vi, nhiều việc quá hạn nhất đứng trước."""
        return {"onboardings": await onboarding.overview(s, status, limit)}

    @m.hr_tool("onboarding_task_add", "Thêm việc tiếp nhận", "onboarding.manage")
    async def onboarding_task_add(s: Session, employee_code: EmpCode, title: Text, assignee: Literal["employee", "manager", "hr", "unit"],
                                  due_date: date, description: OptText = None,
                                  unit_code: Annotated[str | None, Field(description="Chỉ dùng khi assignee = unit")] = None, required: bool = True):
        """Thêm một việc riêng cho người này, ngoài mẫu."""
        return await onboarding.add_task(s, employee_code, title, description, assignee, unit_code, due_date, required)

    @m.hr_tool("onboarding_task_adjust", "Bỏ qua hoặc mở lại việc", "onboarding.manage", destructive=True)
    async def onboarding_task_adjust(s: Session, task_id: int, action: Literal["skip", "reopen"], note: Reason):
        """skip: bỏ qua việc không cần làm; reopen: mở lại việc đã đánh dấu xong/bỏ qua."""
        return await onboarding.adjust_task(s, task_id, action, note)

    @m.hr_tool("onboarding_close", "Kết thúc tiếp nhận", "onboarding.manage", destructive=True)
    async def onboarding_close(s: Session, employee_code: EmpCode, result: Literal["completed", "cancelled"], note: OptText = None):
        """completed: cần xong mọi việc bắt buộc; hãy báo record_still_missing nếu có. cancelled: người này không nhận việc, cần note."""
        return await onboarding.close(s, employee_code, result, note)

    @m.hr_tool("onboarding_template_list", "Xem mẫu tiếp nhận", "onboarding.manage", "onboarding.template", read=True)
    async def onboarding_template_list(s: Session):
        """Các mẫu checklist tiếp nhận."""
        return {"templates": await onboarding.templates(s)}

    @m.hr_tool("onboarding_template_save", "Tạo/sửa mẫu tiếp nhận", "onboarding.template", destructive=True)
    async def onboarding_template_save(s: Session, template_code: Text, name: Text, tasks: Annotated[list[TemplateTask], Field(min_length=1, max_length=100)]):
        """Lưu mẫu. tasks là danh sách ĐẦY ĐỦ, thay thế danh sách cũ. Không ảnh hưởng checklist đang chạy."""
        return await onboarding.save_template(s, template_code, name, [t.model_dump() for t in tasks])

    # ---------- Chặng 2: thử việc ----------
    LongText = Annotated[str, Field(min_length=3, max_length=5000)]

    @m.hr_tool("probation_start", "Mở kỳ thử việc", "probation.manage")
    async def probation_start(s: Session, employee_code: EmpCode,
                              start_date: Annotated[date | None, Field(description="Bỏ trống = ngày vào làm")] = None,
                              end_date: Annotated[date | None, Field(description="Ngày cuối thử việc; bỏ trống = đủ 2 tháng")] = None):
        """Mở kỳ thử việc, tối đa 2 tháng, không gia hạn. Nhân viên phải có quản lý trực tiếp."""
        return await probation.start(s, employee_code, start_date, end_date)

    @m.hr_tool("probation_goals_set", "Đặt mục tiêu thử việc", "probation.submit", "probation.manage", destructive=True)
    async def probation_goals_set(s: Session, employee_code: EmpCode, goals: Annotated[list[Text], Field(max_length=20)]):
        """Đặt danh sách ĐẦY ĐỦ mục tiêu thử việc (thay danh sách cũ). Chỉ sửa được trước khi trình đánh giá. Nhân viên xem được."""
        return await probation.set_goals(s, employee_code, goals)

    @m.hr_tool("probation_get", "Xem hồ sơ thử việc", "probation.read", read=True)
    async def probation_get(s: Session, employee_code: MyOrEmp = None):
        """Thời hạn, mục tiêu, bước đang chờ và các lần đánh giá. Người đang thử việc chỉ thấy nhận xét dành cho họ, sau khi đã phê duyệt."""
        return await probation.get(s, employee_code)

    @m.hr_tool("probation_list", "Danh sách thử việc", "probation.read", read=True)
    async def probation_list(s: Session, view: Annotated[Literal["open", "follow_up", "concluded"], Field(
            description="open: chưa kết luận, sắp hết hạn trước; follow_up: đã kết luận nhưng còn thiếu hợp đồng/thủ tục nghỉ; concluded: đã kết luận")] = "open",
            limit: Limit = 50):
        """Theo dõi thử việc trong phạm vi người dùng."""
        return {"probations": await probation.overview(s, view, limit)}

    @m.hr_tool("probation_evaluation_submit", "Bước 1: trình đánh giá thử việc", "probation.submit")
    async def probation_evaluation_submit(
            s: Session, employee_code: EmpCode, recommendation: Literal["pass", "fail"],
            internal_comment: Annotated[LongText, Field(description="Nhận xét nội bộ cho giám đốc nhân sự và tổng giám đốc; nhân viên không thấy")],
            employee_feedback: Annotated[LongText, Field(description="Nhận xét nhân viên sẽ đọc được sau khi phê duyệt")],
            goal_results: list[GoalResult] = []):
        """Quản lý TRỰC TIẾP trình kết quả thử việc. Kết luận và nhận xét phải do người dùng đưa ra; có thể giúp diễn đạt nhưng không tự đánh giá thay."""
        return await probation.submit(s, employee_code, recommendation, internal_comment, employee_feedback, [g.model_dump() for g in goal_results])

    @m.hr_tool("probation_evaluation_review", "Bước 2: review đánh giá thử việc", "probation.review", destructive=True)
    async def probation_evaluation_review(s: Session, employee_code: EmpCode, decision: Literal["endorse", "return"], note: Reason):
        """Giám đốc nhân sự: endorse chuyển tổng giám đốc phê duyệt kèm ý kiến; return trả lại quản lý trực tiếp.
        Trước khi gọi: trình bày probation_get và chờ người dùng quyết định rõ ràng cho đúng người này."""
        return await probation.review(s, employee_code, decision, note)

    @m.hr_tool("probation_evaluation_approve", "Bước 3: phê duyệt kết quả thử việc", "probation.approve", destructive=True)
    async def probation_evaluation_approve(s: Session, employee_code: EmpCode, decision: Literal["approve", "return"], note: OptText = None):
        """Tổng giám đốc: approve chốt ĐÚNG kết luận quản lý đã trình (đạt hoặc không đạt); return trả lại, cần note.
        Trước khi gọi: nêu rõ kết luận sắp được chốt, ý kiến giám đốc nhân sự, và chờ người dùng quyết định cho đúng người này."""
        return await probation.approve(s, employee_code, decision, note)

    @m.hr_tool("probation_cancel", "Huỷ kỳ thử việc", "probation.manage", destructive=True)
    async def probation_cancel(s: Session, employee_code: EmpCode, reason: Reason):
        """Huỷ kỳ thử việc mở nhầm hoặc khi nhân viên thôi việc giữa chừng."""
        return await probation.cancel(s, employee_code, reason)

    # ---------- Chặng 3: chấm công ----------
    @m.hr_tool("shift_list", "Xem các ca làm việc", read=True)
    async def shift_list(s: Session):
        """Các ca làm việc. Ai không được phân ca riêng thì theo ca is_default. work_days: 1 = thứ hai ... 7 = chủ nhật."""
        return {"shifts": await attendance.shifts(s)}

    @m.hr_tool("shift_create", "Tạo ca đặc biệt", "attendance.shift")
    async def shift_create(s: Session, shift_code: Text, name: Text, start_time: time,
                           end_time: Annotated[time, Field(description="Nhỏ hơn hoặc bằng start_time = kết thúc hôm sau")],
                           work_days: Annotated[list[Annotated[int, Field(ge=1, le=7)]], Field(min_length=1, description="1 = thứ hai ... 7 = chủ nhật")],
                           break_start: time | None = None, break_end: time | None = None):
        """Tạo ca riêng, có thể qua đêm. Giờ của ca không sửa được sau khi tạo. Tạo xong dùng shift_assign để phân người."""
        return await attendance.create_shift(s, shift_code, name, start_time, end_time, break_start, break_end, work_days)

    @m.hr_tool("shift_assign", "Phân ca", "attendance.manage", destructive=True)
    async def shift_assign(s: Session, employee_code: EmpCode, shift_code: Text, valid_from: date,
                           valid_to: Annotated[date | None, Field(description="Bỏ trống = tới khi có thay đổi")] = None):
        """Phân ca riêng cho nhân viên; phân về ca mặc định để kết thúc ca riêng. Ngày trong quá khứ sẽ làm tính lại công các ngày đó."""
        return await attendance.assign_shift(s, employee_code, shift_code, valid_from, valid_to)

    @m.hr_tool("attendance_sync_run", "Đồng bộ dữ liệu chấm công", "attendance.import")
    async def attendance_sync_run(s: Session, from_date: date, to_date: date):
        """Chạy ETL lấy dữ liệu từ hệ thống chấm công, tối đa 31 ngày, chạy lại không bị trùng.
        Báo cho người dùng số bản ghi không khớp nhân viên (unmatched) và cảnh báo dữ liệu giả lập nếu có."""
        return await attendance.sync(s, attendance_source, from_date, to_date)

    @m.hr_tool("attendance_sync_history", "Lịch sử đồng bộ chấm công", "attendance.import", read=True)
    async def attendance_sync_history(s: Session, limit: Limit = 10):
        """Các lần chạy ETL gần nhất."""
        return {"runs": await attendance.sync_history(s, limit)}

    @m.hr_tool("attendance_get", "Xem công theo ngày", "attendance.read", read=True)
    async def attendance_get(s: Session, employee_code: MyOrEmp = None,
                             from_date: Annotated[date | None, Field(description="Mặc định: 14 ngày gần nhất")] = None, to_date: date | None = None):
        """Công từng ngày. status: ok, late_or_early, absent (vắng không phép), missing_punch (thiếu một lần chấm), leave, holiday, day_off,
        work_credit: công được tính của ngày làm việc (1, 0.5 hoặc 0).
        pending (ca chưa kết thúc), no_data (chưa đồng bộ, KHÔNG phải vắng). overtime_minutes chỉ gồm giờ đã duyệt và có mặt thực tế."""
        end = to_date or s.today
        return await attendance.daily(s, employee_code, from_date or end - timedelta(days=13), end)

    @m.hr_tool("attendance_summary", "Tổng hợp công tháng", "attendance.read", read=True)
    async def attendance_summary(s: Session, year: Annotated[int, Field(ge=2000, le=2100)], month: Annotated[int, Field(ge=1, le=12)],
                                 unit_code: Annotated[str | None, Field(description="Lọc theo đơn vị, gồm đơn vị con")] = None,
                                 only_issues: Annotated[bool, Field(description="Chỉ người vắng, thiếu chấm, đi muộn, về sớm")] = False, limit: Limit = 50):
        """Tổng công theo người trong một tháng, trong phạm vi người dùng. Nếu no_data_days > 0 thì số liệu chưa đủ, phải nói rõ."""
        return await attendance.summary(s, year, month, unit_code, only_issues, limit)

    @m.hr_tool("attendance_explain", "Giải trình công", "attendance.correct.propose")
    async def attendance_explain(s: Session, work_date: date, reason: Reason,
                                 check_in: Annotated[time | None, Field(description="Giờ vào thực tế, chỉ khi quên chấm hoặc máy ghi sai")] = None,
                                 check_out: Annotated[time | None, Field(description="Giờ ra thực tế, chỉ khi quên chấm hoặc máy ghi sai")] = None):
        """Người dùng tự giải trình ngày đi muộn, về sớm hoặc quên chấm của CHÍNH MÌNH; gửi trước ngày 17. Quản lý duyệt bằng change_request_decide.
        Không được duyệt thì trừ nửa công. Vừa sau 8:30 vừa trước 16:30 thì không giải trình được, phải xin nghỉ phép bù (leave_request_create)."""
        return await attendance.propose_explanation(s, work_date, check_in, check_out, reason)

    # ---------- Làm thêm giờ ----------
    @m.hr_tool("overtime_submit", "Bước 1: trình làm thêm giờ", "overtime.submit")
    async def overtime_submit(s: Session, employee_codes: Annotated[list[str], Field(min_length=1, max_length=100)], work_date: date, start_time: time,
                              end_time: Annotated[time, Field(description="Nhỏ hơn hoặc bằng start_time = sang hôm sau")], reason: Reason):
        """Quản lý TRỰC TIẾP trình làm thêm giờ cho một hoặc nhiều nhân viên, cùng ngày và cùng khung giờ. Không được trùng ca làm việc."""
        return await overtime.submit(s, employee_codes, work_date, start_time, end_time, reason)

    @m.hr_tool("overtime_list", "Danh sách làm thêm giờ", "overtime.read", read=True)
    async def overtime_list(s: Session, overtime_id: int | None = None,
                            status: Literal["submitted", "reviewed", "approved", "rejected", "cancelled"] | None = None, limit: Limit = 20):
        """Yêu cầu làm thêm trong phạm vi, kèm tổng giờ tháng/năm của từng người và limit_warnings. Luôn nêu cảnh báo cho người duyệt."""
        return {"requests": await overtime.list_requests(s, overtime_id, status, limit)}

    @m.hr_tool("overtime_review", "Bước 2: review làm thêm giờ", "overtime.review", destructive=True)
    async def overtime_review(s: Session, overtime_id: int, decision: Literal["endorse", "reject"], note: OptText = None):
        """Giám đốc nhân sự: endorse chuyển tổng giám đốc; reject từ chối, cần note. Xem overtime_list và chờ người dùng quyết định cho đúng yêu cầu này."""
        return await overtime.review(s, overtime_id, decision, note)

    @m.hr_tool("overtime_approve", "Bước 3: duyệt làm thêm giờ", "overtime.approve", destructive=True)
    async def overtime_approve(s: Session, overtime_id: int, decision: Literal["approve", "reject"], note: OptText = None):
        """Tổng giám đốc: approve hoặc reject (cần note). Xem overtime_list và chờ người dùng quyết định cho đúng yêu cầu này."""
        return await overtime.approve(s, overtime_id, decision, note)

    @m.hr_tool("overtime_cancel", "Huỷ yêu cầu làm thêm của tôi", "overtime.submit", destructive=True)
    async def overtime_cancel(s: Session, overtime_id: int):
        """Người trình huỷ yêu cầu đang xử lý, hoặc đã duyệt nhưng chưa tới giờ."""
        return await overtime.cancel(s, overtime_id)

    # ---------- Chặng 4: trả lương ----------
    @m.hr_tool("payroll_calculate", "Tính bảng lương", "payroll.prepare")
    async def payroll_calculate(s: Session, year: Year, month: Month):
        """Tính (hoặc tính lại) bảng lương nháp của tháng: công từ 19 tháng trước đến 18 tháng này. Chưa trình cho ai.
        Phải báo blockers (chặn trình), warnings, dữ liệu giả lập nếu có. Không ai sửa tay được dòng lương; muốn đổi thì sửa công, phép, lương rồi tính lại."""
        return await payroll.calculate(s, date(year, month, 1))

    @m.hr_tool("payroll_list", "Danh sách kỳ lương", "payroll.read", read=True)
    async def payroll_list(s: Session, limit: Limit = 12):
        """Các kỳ lương và trạng thái: draft, submitted, reviewed, approved, paid."""
        return {"periods": await payroll.periods(s, limit)}

    @m.hr_tool("payroll_get", "Xem tổng hợp bảng lương", "payroll.read", read=True)
    async def payroll_get(s: Session, year: Year, month: Month):
        """Tổng bảng lương, so với tháng trước, theo đơn vị, cảnh báo. Chi tiết từng người dùng payroll_lines."""
        return await payroll.get(s, date(year, month, 1))

    @m.hr_tool("payroll_lines", "Xem chi tiết bảng lương", "payroll.read", read=True)
    async def payroll_lines(s: Session, year: Year, month: Month, employee_code: Annotated[str | None, Field(description="Chỉ một người")] = None,
                            unit_code: Annotated[str | None, Field(description="Lọc theo đơn vị, gồm đơn vị con")] = None,
                            only_issues: bool = False, limit: Limit = 20, offset: Annotated[int, Field(ge=0)] = 0):
        """Từng dòng lương: công, bảo hiểm, thuế, thực nhận, blockers, warnings, thực nhận tháng trước (previous_net)."""
        return await payroll.lines(s, date(year, month, 1), employee_code, unit_code, only_issues, limit, offset)

    @m.hr_tool("payroll_submit", "Bước 1: trình bảng lương", "payroll.prepare", destructive=True)
    async def payroll_submit(s: Session, year: Year, month: Month):
        """Trình bảng lương đã tính. Khoá dữ liệu công, phép, ca, mức lương của kỳ. Không trình được khi còn blockers."""
        return await payroll.submit(s, date(year, month, 1))

    @m.hr_tool("payroll_recall", "Rút lại bảng lương đã trình", "payroll.prepare", destructive=True)
    async def payroll_recall(s: Session, year: Year, month: Month, note: Reason):
        """Người trình rút lại khi giám đốc nhân sự chưa review, để sửa dữ liệu."""
        return await payroll.recall(s, date(year, month, 1), note)

    @m.hr_tool("payroll_review", "Bước 2: review bảng lương", "payroll.review", destructive=True)
    async def payroll_review(s: Session, year: Year, month: Month, decision: Literal["endorse", "return"], note: OptText = None):
        """Giám đốc nhân sự: endorse chuyển tổng giám đốc; return trả lại để sửa, cần note. Trình bày payroll_get và chờ người dùng quyết định cho đúng tháng này."""
        return await payroll.review(s, date(year, month, 1), decision, note)

    @m.hr_tool("payroll_approve", "Bước 3: duyệt bảng lương", "payroll.approve", destructive=True)
    async def payroll_approve(s: Session, year: Year, month: Month, decision: Literal["approve", "return"], note: OptText = None):
        """Tổng giám đốc: approve (không hoàn tác được) hoặc return (cần note). Trình bày payroll_get, cảnh báo, và chờ người dùng quyết định cho đúng tháng này."""
        return await payroll.approve(s, date(year, month, 1), decision, note)

    @m.hr_tool("payroll_payment_list", "Danh sách chuyển khoản lương", "payroll.pay", read=True)
    async def payroll_payment_list(s: Session, year: Year, month: Month, limit: Limit = 50, offset: Annotated[int, Field(ge=0)] = 0):
        """Tài khoản và số tiền từng người, sau khi bảng lương được duyệt. Hệ thống không tự chuyển tiền. Dữ liệu rất nhạy cảm."""
        return await payroll.payment_list(s, date(year, month, 1), limit, offset)

    @m.hr_tool("payroll_mark_paid", "Ghi nhận đã trả lương", "payroll.pay", destructive=True)
    async def payroll_mark_paid(s: Session, year: Year, month: Month, paid_on: date):
        """Ghi nhận công ty đã chuyển lương xong cho mọi người; không hoàn tác được."""
        return await payroll.mark_paid(s, date(year, month, 1), paid_on)

    @m.hr_tool("payslip_get", "Phiếu lương của tôi", "payslip.read", read=True)
    async def payslip_get(s: Session, month: Annotated[YearMonth | None, Field(description="Bỏ trống = kỳ mới nhất")] = None):
        """Phiếu lương của chính người dùng, chỉ có sau khi tổng giám đốc duyệt."""
        return await payroll.payslip(s, _first(month) if month else None)

    @m.hr_tool("dependent_list", "Xem người phụ thuộc", "dependent.read", read=True)
    async def dependent_list(s: Session, employee_code: MyOrEmp = None):
        """Người phụ thuộc đã được duyệt để giảm trừ thuế."""
        return await payroll.dependents(s, employee_code)

    @m.hr_tool("dependent_add_propose", "Đề nghị đăng ký người phụ thuộc", "dependent.propose")
    async def dependent_add_propose(s: Session, full_name: Text, relationship: Text, from_month: YearMonth, reason: Reason,
                                    id_number: Annotated[str | None, Field(max_length=50, description="CCCD, mã số thuế hoặc số giấy khai sinh")] = None,
                                    employee_code: MyOrEmp = None):
        """Đăng ký người phụ thuộc để giảm trừ thuế từ tháng from_month."""
        return await payroll.propose_dependent(s, employee_code, full_name, relationship, id_number, _first(from_month), reason)

    @m.hr_tool("dependent_end_propose", "Đề nghị kết thúc người phụ thuộc", "dependent.propose")
    async def dependent_end_propose(s: Session, dependent_id: int, to_month: Annotated[YearMonth, Field(description="Tháng cuối còn được giảm trừ, YYYY-MM")],
                                    reason: Reason, employee_code: MyOrEmp = None):
        """Ngừng giảm trừ cho một người phụ thuộc sau tháng to_month."""
        return await payroll.propose_dependent_end(s, employee_code, dependent_id, _first(to_month), reason)

    @m.hr_tool("payroll_policy_get", "Xem tham số bảo hiểm, thuế", read=True)
    async def payroll_policy_get(s: Session):
        """Tỷ lệ bảo hiểm, mức trần, giảm trừ, biểu thuế theo từng ngày hiệu lực, kèm căn cứ pháp lý."""
        return {"policies": await payroll.policies(s)}

    @m.hr_tool("payroll_policy_propose", "Đề nghị đổi tham số bảo hiểm, thuế", "payroll.policy.propose")
    async def payroll_policy_propose(s: Session, effective_month: YearMonth, legal_basis: Text, reason: Reason, reference_salary: Money | None = None,
                                     regional_minimum_wage: Money | None = None, personal_deduction: Money | None = None,
                                     dependent_deduction: Money | None = None, flat_tax_threshold: Money | None = None):
        """Khi luật đổi mức lương cơ sở, lương tối thiểu vùng, giảm trừ hoặc ngưỡng khấu trừ 10%. Số liệu và căn cứ do người dùng cung cấp, không tự điền."""
        return await payroll.propose_policy(s, _first(effective_month), legal_basis, _set(
            reference_salary=reference_salary, regional_minimum_wage=regional_minimum_wage, personal_deduction=personal_deduction,
            dependent_deduction=dependent_deduction, flat_tax_threshold=flat_tax_threshold), reason)

    # ---------- Chặng 5: đánh giá định kỳ ----------
    @m.hr_tool("appraisal_open", "Mở kỳ đánh giá", "appraisal.manage")
    async def appraisal_open(s: Session, cycle: Annotated[str, Field(pattern=r"^20\d\d-H[12]$", description="2026-H1 = 01/01-30/06, 2026-H2 = 01/07-31/12")],
                             self_due: Annotated[date | None, Field(description="Hạn tự đánh giá; mặc định sau 7 ngày")] = None,
                             manager_due: Annotated[date | None, Field(description="Hạn quản lý nộp; mặc định sau hạn tự đánh giá 7 ngày")] = None):
        """Mở kỳ đánh giá nửa năm cho toàn công ty. Báo rõ ai không tham gia và quản lý nào chưa có quyền xếp loại (managers_without_permission)."""
        return await appraisal.open_cycle(s, cycle, self_due, manager_due)

    @m.hr_tool("appraisal_roster_sync", "Cập nhật danh sách đánh giá", "appraisal.manage", destructive=True)
    async def appraisal_roster_sync(s: Session, cycle: Cycle = None):
        """Cập nhật kỳ đang mở theo nhân sự hiện tại: người mới, người nghỉ, đổi quản lý. Nhóm bị ảnh hưởng phải nộp lại."""
        return await appraisal.sync(s, cycle)

    @m.hr_tool("appraisal_my", "Đánh giá của tôi", "appraisal.self", read=True)
    async def appraisal_my(s: Session):
        """Bản tự đánh giá và kết quả qua các kỳ của chính người dùng."""
        return await appraisal.mine(s)

    @m.hr_tool("appraisal_self", "Tự đánh giá", "appraisal.self")
    async def appraisal_self(s: Session, rating: Rating, comment: Annotated[str, Field(min_length=3, max_length=4000, description="Kết quả công việc trong kỳ, do người dùng nêu")],
                             cycle: Cycle = None):
        """Người dùng tự xếp loại: A = vượt yêu cầu, B = đạt yêu cầu, C = chưa đạt. Sửa được tới khi quản lý xếp loại."""
        return await appraisal.self_assess(s, cycle, rating, comment)

    @m.hr_tool("appraisal_list", "Xem hồ sơ đánh giá", "appraisal.read", read=True)
    async def appraisal_list(s: Session, cycle: Cycle = None, manager_code: Annotated[str | None, Field(description="Chỉ nhóm của quản lý này")] = None,
                             rating: Rating | None = None, limit: Limit = 30, offset: Annotated[int, Field(ge=0)] = 0):
        """Từng người trong phạm vi: tự đánh giá, xếp loại, nhận xét, đề xuất, kỳ trước. Xếp loại của nhóm chưa nộp thì trống.
        internal_comment là nội bộ, không chuyển cho nhân viên."""
        return await appraisal.team(s, cycle, manager_code, rating, limit, offset)

    @m.hr_tool("appraisal_rate", "Xếp loại nhân viên", "appraisal.rate")
    async def appraisal_rate(s: Session, employee_code: EmpCode, rating: Rating,
                             feedback: Annotated[str, Field(min_length=3, max_length=4000, description="Nhận xét gửi nhân viên sau khi duyệt")],
                             internal_comment: Annotated[str | None, Field(max_length=4000, description="Nội bộ, nhân viên không thấy")] = None,
                             recommendation: Annotated[Literal["none", "raise", "grade", "raise_and_grade"], Field(
                                 description="Đề xuất: raise = tăng lương, grade = tăng bậc; loại C không được đề xuất")] = "none", cycle: Cycle = None):
        """Quản lý TRỰC TIẾP xếp loại A/B/C. Xếp loại và nhận xét phải do người dùng quyết định, không tự chấm thay. Sửa được tới khi nộp."""
        return await appraisal.rate(s, cycle, employee_code, rating, feedback, internal_comment, recommendation)

    @m.hr_tool("appraisal_submit", "Nộp kết quả nhóm lên cấp trên", "appraisal.rate", destructive=True)
    async def appraisal_submit(s: Session, note: OptText = None, cycle: Cycle = None):
        """Gom kết quả nhóm mình và các nhóm bên dưới rồi nộp lên cấp trên. Phải xếp loại hết nhóm và mọi quản lý cấp dưới đã nộp.
        Trước khi nộp, trình bày appraisal_progress cho người dùng xác nhận."""
        return await appraisal.submit(s, cycle, note)

    @m.hr_tool("appraisal_return", "Trả lại kết quả của một quản lý", "appraisal.rate", "appraisal.review", "appraisal.approve", destructive=True)
    async def appraisal_return(s: Session, manager_code: EmpCode, note: Reason, cycle: Cycle = None):
        """Trả bộ hồ sơ của một quản lý để làm lại. Cấp trên trả khi mình chưa nộp; giám đốc nhân sự khi đã gom đủ; tổng giám đốc khi chờ duyệt."""
        return await appraisal.send_back(s, cycle, manager_code, note)

    @m.hr_tool("appraisal_progress", "Tiến độ và tổng hợp đánh giá", "appraisal.rate", "appraisal.manage", "appraisal.review", "appraisal.approve", read=True)
    async def appraisal_progress(s: Session, cycle: Cycle = None):
        """Quản lý nào đã nộp, số tự đánh giá, số A/B/C và số đề xuất theo từng nhóm trong phạm vi."""
        return await appraisal.progress(s, cycle)

    @m.hr_tool("appraisal_review", "Review kết quả toàn công ty", "appraisal.review", destructive=True)
    async def appraisal_review(s: Session, note: OptText = None, cycle: Cycle = None):
        """Giám đốc nhân sự review khi đã gom đủ, chuyển tổng giám đốc. Không đồng ý thì dùng appraisal_return. Trình bày appraisal_progress trước."""
        return await appraisal.review(s, cycle, note)

    @m.hr_tool("appraisal_approve", "Duyệt kết quả toàn công ty", "appraisal.approve", destructive=True)
    async def appraisal_approve(s: Session, note: OptText = None, cycle: Cycle = None):
        """Tổng giám đốc duyệt một lần cho cả kỳ, không hoàn tác được; nhân viên sẽ thấy kết quả. Không đồng ý thì dùng appraisal_return."""
        return await appraisal.approve(s, cycle, note)

    @m.hr_tool("appraisal_raise_list", "Danh sách đề xuất tăng lương, tăng bậc", "appraisal.result", read=True)
    async def appraisal_raise_list(s: Session, cycle: Cycle = None, limit: Limit = 50, offset: Annotated[int, Field(ge=0)] = 0):
        """Người được quản lý đề xuất tăng lương/bậc trong kỳ đã duyệt, kèm xếp loại. Đây là căn cứ, chưa thay đổi lương."""
        return await appraisal.raise_list(s, cycle, limit, offset)

    # ---------- Chặng 6: biến động nhân sự ----------
    @m.hr_tool("appointment_propose", "Trình bổ nhiệm", "employee.transfer.propose")
    async def appointment_propose(s: Session, employee_code: EmpCode, job_title: Annotated[str, Field(min_length=1, max_length=300, description="Chức danh mới")],
                                  reason: Reason, unit_code: OptText = None,
                                  manager_code: Annotated[str | None, Field(description="Cấp trên trực tiếp mới; bỏ trống = giữ nguyên")] = None,
                                  team_codes: Annotated[list[str], Field(max_length=100, description="Mã những người sẽ báo cáo cho người được bổ nhiệm")] = [],
                                  effective_from: Annotated[date | None, Field(description="Mặc định: hiệu lực ngay khi duyệt")] = None):
        """Quản lý TRỰC TIẾP trình bổ nhiệm; giám đốc nhân sự review, tổng giám đốc duyệt. Có 6 tháng thử thách kể từ ngày hiệu lực.
        Lương, phụ cấp chức vụ và vai trò trong hệ thống được đề nghị riêng."""
        return await moves.propose_appointment(s, employee_code, job_title, unit_code, manager_code, team_codes, effective_from, reason)

    @m.hr_tool("appointment_result_propose", "Trình kết quả thử thách bổ nhiệm", "employee.transfer.propose")
    async def appointment_result_propose(s: Session, employee_code: EmpCode, result: Literal["confirm", "fail"],
                                         feedback: Annotated[str, Field(min_length=3, max_length=2000, description="Nhận xét gửi nhân viên sau khi duyệt")], reason: Reason):
        """Quản lý TRỰC TIẾP trình kết quả. confirm: giữ vị trí, trình được từ 30 ngày trước khi hết hạn. fail: trình bất cứ lúc nào;
        khi duyệt, nhân viên và đội về vị trí, quản lý cũ. Kết luận phải do người dùng quyết định. reason là nội bộ, nhân viên không thấy."""
        return await moves.propose_result(s, employee_code, result, feedback, reason)

    @m.hr_tool("personnel_move_list", "Quyết định điều chuyển, bổ nhiệm", "employee.move.read", read=True)
    async def personnel_move_list(s: Session, employee_code: OptText = None, status: Annotated[
            Literal["scheduled", "done", "trial", "confirmed", "reverted", "cancelled", "error"] | None, Field(
                description="scheduled: chờ ngày hiệu lực; trial: đang thử thách; reverted: không đạt, đã về vị trí cũ; error: tới ngày nhưng không áp dụng được")] = None,
            limit: Limit = 30, offset: Annotated[int, Field(ge=0)] = 0):
        """Các quyết định đã được duyệt trong phạm vi người dùng. Đề nghị chưa duyệt nằm ở change_request_list."""
        return await moves.list_moves(s, employee_code, status, limit, offset)

    @m.hr_tool("personnel_move_cancel", "Huỷ quyết định chưa hiệu lực", "employee.transfer.approve", destructive=True)
    async def personnel_move_cancel(s: Session, move_id: int, note: Reason):
        """Người duyệt huỷ một quyết định chưa tới ngày hiệu lực. Nhân viên xem được note."""
        return await moves.cancel(s, move_id, note)

    @m.hr_tool("pay_grade_list", "Xem thang bậc lương", "payscale.read", read=True)
    async def pay_grade_list(s: Session):
        """Các ngạch, bậc và mức lương đang áp dụng, kèm mức sắp áp dụng."""
        return await moves.list_grades(s)

    @m.hr_tool("pay_grade_propose", "Đề nghị tạo, sửa thang bậc lương", "payscale.propose")
    async def pay_grade_propose(s: Session, grade: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,20}$", description="Mã ngạch, ví dụ CV")], name: Text,
                                salaries: Annotated[list[Money], Field(max_length=30, description="Lương cơ bản từng bậc, VND/tháng, từ bậc 1; danh sách rỗng = ngừng dùng ngạch")],
                                effective_from: date, reason: Reason):
        """Tạo ngạch mới hoặc thay toàn bộ các bậc của ngạch từ một ngày; giám đốc nhân sự review, tổng giám đốc duyệt.
        Lương của người đang hưởng không tự đổi. Số liệu phải do người dùng cung cấp."""
        return await moves.propose_grade(s, grade, name, salaries, effective_from, reason)

    # ---------- Chặng 7: nghỉ việc ----------
    @m.hr_tool("resignation_submit", "Nộp đơn xin nghỉ việc", "resignation.submit")
    async def resignation_submit(s: Session, last_day: Annotated[date, Field(description="Ngày làm việc cuối cùng")], reason: Reason):
        """Nộp đơn nghỉ việc cho CHÍNH người dùng. Đọc lại ngày cuối và chờ họ xác nhận rõ ràng trước khi gọi. Thời gian báo trước theo luật: 45 ngày (hợp đồng không thời hạn),
        30 ngày (12-36 tháng), 3 ngày làm việc (dưới 12 tháng); thiếu thì chỉ cảnh báo."""
        return await offboarding.submit(s, last_day, reason)

    @m.hr_tool("resignation_withdraw", "Rút đơn nghỉ việc", "resignation.submit", destructive=True)
    async def resignation_withdraw(s: Session):
        """Người dùng rút đơn nghỉ việc của mình khi tổng giám đốc chưa duyệt."""
        return await offboarding.withdraw(s)

    @m.hr_tool("resignation_confirm", "Xác nhận đơn nghỉ việc", "resignation.confirm")
    async def resignation_confirm(s: Session, employee_code: EmpCode, comment: Annotated[str, Field(min_length=3, max_length=1000, description="Ý kiến của quản lý, nhân viên không thấy")],
                                  successor_code: Successor = None):
        """Quản lý TRỰC TIẾP xác nhận đã nhận đơn và chuyển giám đốc nhân sự. Quản lý không từ chối đơn; ý kiến không đồng ý ghi vào comment."""
        return await offboarding.confirm(s, employee_code, comment, successor_code)

    @m.hr_tool("offboarding_get", "Hồ sơ nghỉ việc", "offboarding.read", read=True)
    async def offboarding_get(s: Session, employee_code: MyOrEmp = None):
        """Đơn nghỉ việc, tiến độ bàn giao, hạn trả quyết toán (final_pay_by) và số ngày phép sẽ được trả tiền của một người."""
        return await offboarding.get(s, employee_code)

    @m.hr_tool("offboarding_list", "Danh sách nghỉ việc", "offboarding.read", read=True)
    async def offboarding_list(s: Session, only_open: Annotated[bool, Field(description="Chỉ người chưa bàn giao xong")] = True, limit: Limit = 50):
        """Đơn đang xử lý và tiến độ bàn giao trong phạm vi người dùng."""
        return await offboarding.overview(s, only_open, limit)

    @m.hr_tool("offboarding_item_add", "Thêm mục bàn giao", "offboarding.asset", "offboarding.work", "offboarding.debt")
    async def offboarding_item_add(s: Session, employee_code: EmpCode, category: Literal["asset", "work", "debt"], title: Text):
        """Thêm mục bàn giao cụ thể, ví dụ một máy tính hay một khoản tạm ứng. Tài sản do nhân sự, công việc do quản lý trực tiếp, công nợ do chuyên viên lương phụ trách."""
        return await offboarding.add_item(s, employee_code, category, title)

    @m.hr_tool("offboarding_item_update", "Xác nhận mục bàn giao", "offboarding.asset", "offboarding.work", "offboarding.debt", destructive=True)
    async def offboarding_item_update(s: Session, item_id: int, status: Literal["pending", "done", "issue"], note: OptText = None,
                                      amount: Annotated[Decimal | None, Field(ge=0, description="Chỉ cho công nợ: số tiền còn phải thu, VND")] = None):
        """done: đã nhận bàn giao đủ; issue: còn vướng, cần note. Chỉ gọi khi người dùng nói đã kiểm tra thực tế. Số nợ chỉ được ghi nhận, KHÔNG tự trừ vào lương."""
        return await offboarding.update_item(s, item_id, status, amount, note)

    @m.hr_tool("settlement_calculate", "Tính quyết toán nghỉ việc", "payroll.prepare")
    async def settlement_calculate(s: Session, employee_code: EmpCode):
        """Tính lương kỳ cuối và tiền phép chưa nghỉ của người đã nghỉ, tách khỏi bảng lương tháng để trả trong 14 ngày làm việc. Chạy lại được khi còn là bản nháp."""
        return await settlement.calculate(s, employee_code)

    @m.hr_tool("settlement_get", "Xem quyết toán nghỉ việc", "payroll.read", read=True)
    async def settlement_get(s: Session, employee_code: EmpCode):
        """Chi tiết quyết toán, hạn trả (due_by), cảnh báo. Tài khoản nhận tiền chỉ hiện với người trả lương sau khi được duyệt."""
        return await settlement.get(s, employee_code)

    @m.hr_tool("settlement_submit", "Bước 1: trình quyết toán", "payroll.prepare", destructive=True)
    async def settlement_submit(s: Session, employee_code: EmpCode):
        """Trình giám đốc nhân sự. Trình bày settlement_get và cảnh báo, chờ người dùng xác nhận."""
        return await settlement.step(s, employee_code, "submit")

    @m.hr_tool("settlement_review", "Bước 2: review quyết toán", "payroll.review", destructive=True)
    async def settlement_review(s: Session, employee_code: EmpCode, decision: Literal["endorse", "return"], note: OptText = None):
        """Giám đốc nhân sự: endorse chuyển tổng giám đốc; return trả lại, cần note. Trình bày settlement_get và chờ người dùng quyết định cho đúng người này."""
        return await settlement.step(s, employee_code, "review" if decision == "endorse" else "return", note)

    @m.hr_tool("settlement_approve", "Bước 3: duyệt quyết toán", "payroll.approve", destructive=True)
    async def settlement_approve(s: Session, employee_code: EmpCode, decision: Literal["approve", "return"], note: OptText = None):
        """Tổng giám đốc: approve (không hoàn tác được) hoặc return (cần note). Trình bày settlement_get và chờ người dùng quyết định cho đúng người này."""
        return await settlement.step(s, employee_code, decision, note)

    @m.hr_tool("settlement_mark_paid", "Ghi nhận đã trả quyết toán", "payroll.pay", destructive=True)
    async def settlement_mark_paid(s: Session, employee_code: EmpCode, paid_on: date):
        """Chỉ gọi khi người dùng nói đã chuyển tiền thật."""
        return await settlement.step(s, employee_code, "pay", None, paid_on)

    # ---------- Nghỉ phép ----------
    LeaveType = Literal["annual", "sick", "unpaid", "wedding", "maternity"]

    @m.hr_tool("leave_balance", "Xem quỹ phép", "leave.read", read=True)
    async def leave_balance(s: Session, employee_code: MyOrEmp = None, year: Annotated[int | None, Field(ge=2000, le=2100)] = None):
        """Quỹ phép, đã dùng, đang chờ và còn lại. remaining = null nghĩa là loại nghỉ không giới hạn theo quỹ."""
        return await leave.balance(s, employee_code, year or s.today.year)

    @m.hr_tool("leave_request_create", "Tạo đơn nghỉ", "leave.request")
    async def leave_request_create(s: Session, leave_type: LeaveType, start_date: date, end_date: date,
                                   reason: OptText = None, employee_code: MyOrEmp = None):
        """Tạo đơn nghỉ chờ duyệt, tính cả ngày đầu và ngày cuối. Hệ thống tự trừ ngày không làm việc theo ca và ngày lễ đã khai báo."""
        return await leave.request(s, employee_code, leave_type, start_date, end_date, reason)

    @m.hr_tool("leave_request_list", "Danh sách đơn nghỉ", "leave.read", read=True)
    async def leave_request_list(s: Session, employee_code: OptText = None, status: Status | None = None, limit: Limit = 20):
        """Đơn nghỉ trong phạm vi được xem. you_can_decide = true là đơn người dùng có thể duyệt."""
        return {"requests": await leave.list_requests(s, employee_code, status, limit)}

    @m.hr_tool("leave_request_decide", "Duyệt/từ chối đơn nghỉ", "leave.approve", destructive=True)
    async def leave_request_decide(s: Session, leave_id: int, decision: Decision, note: OptText = None):
        """Duyệt hoặc từ chối một đơn nghỉ. Chỉ gọi khi người dùng đã quyết định rõ ràng cho đúng đơn này. Từ chối cần note."""
        return await leave.decide(s, leave_id, decision == "approve", note)

    @m.hr_tool("leave_request_cancel", "Huỷ đơn nghỉ của tôi", "leave.request", destructive=True)
    async def leave_request_cancel(s: Session, leave_id: int):
        """Huỷ đơn nghỉ của chính người dùng."""
        return await leave.cancel(s, leave_id)

    @m.hr_tool("leave_entitlement_set", "Đặt quỹ phép riêng", "leave.manage", destructive=True)
    async def leave_entitlement_set(s: Session, employee_code: EmpCode, leave_type: LeaveType,
                                    year: Annotated[int, Field(ge=2000, le=2100)], days: Annotated[Decimal, Field(ge=0, le=366)]):
        """Đặt TỔNG quỹ nghỉ của một người trong một năm, thay cho công thức chung."""
        return await leave.set_entitlement(s, employee_code, leave_type, year, days)

    @m.hr_tool("holiday_set", "Khai báo ngày lễ", "leave.manage")
    async def holiday_set(s: Session, day: date, name: Text):
        """Khai báo một ngày nghỉ lễ toàn công ty (cần leave.manage phạm vi COMPANY)."""
        return await leave.set_holiday(s, day, name)

    # ---------- Nhập hàng loạt ----------
    @m.hr_tool("import_draft", "Nhập hàng loạt: soạn và kiểm danh sách", "employee.import.propose", "compensation.import.propose")
    async def import_draft(
            s: Session, kind: ImportKind,
            data: Annotated[str | None, Field(max_length=100_000, description="CSV, dòng đầu là tên cột. Ô có dấu phẩy đặt trong ngoặc kép.")] = None,
            mode: Annotated[Literal["replace", "update", "discard"], Field(
                description="replace: bỏ bản nháp cũ, bắt đầu lại; update: thêm người mới và sửa người đã có theo code (cột không gửi hoặc ô trống thì giữ nguyên, muốn xoá ô thì ghi dấu -); discard: xoá bản nháp")] = "replace",
            remove_codes: Annotated[list[str], Field(max_length=500, description="Mã cần bỏ khỏi bản nháp, dùng với mode=update")] = []):
        """Dùng khi người dùng có file nhiều nhân viên hoặc nhiều mức lương. Kiểm từng dòng và lưu bản nháp; CHƯA ghi vào hồ sơ. Tối đa 500 người.
        kind=employees, cột: code*, full_name*, job_title*, unit_code*, hire_date*, manager_code, work_email, date_of_birth, gender, phone, personal_email, address,
        national_id, tax_code, social_insurance_no, bank_name, bank_account, contract_no, contract_type (probation, fixed_term, indefinite), contract_start, contract_end.
        kind=salaries, cột: code*, base_salary HOẶC grade và step, allowance* (tổng phụ cấp), position_allowance (phần chức vụ trong đó), effective_from*.
        Đọc Excel ở dạng văn bản (openpyxl, hoặc pandas với dtype=str); đọc mặc định bằng pandas sẽ mất số 0 ở đầu CCCD, điện thoại, số tài khoản.
        Bỏ dòng ví dụ (dòng 2) của file mẫu. Chép ĐÚNG NGUYÊN VĂN từ file, giữ số 0 ở đầu; không tự điền ô thiếu, không tự đoán khi file mơ hồ. Ngày dạng YYYY-MM-DD, tiền chỉ gồm chữ số.
        File dài thì gửi nhiều lần, mỗi lần khoảng 50 dòng: lần đầu replace, các lần sau update. File hồ sơ có cột lương thì bỏ cột đó, không chép vào đây."""
        return await imports.draft(s, kind, mode, data, remove_codes)

    @m.hr_tool("import_submit", "Nhập hàng loạt: trình duyệt", "employee.import.propose", "compensation.import.propose")
    async def import_submit(s: Session, kind: ImportKind, reason: Reason,
                            expected_rows: Annotated[int, Field(ge=1, description="Số người trong file gốc, đếm từ file chứ không lấy từ kết quả import_draft")]):
        """Trình cả bản nháp. Hồ sơ: giám đốc nhân sự duyệt. Lương: giám đốc nhân sự review, tổng giám đốc duyệt. Duyệt thì cả danh sách được ghi cùng lúc.
        Trước khi gọi: báo người dùng số người, tổng số và các cảnh báo, và chờ họ xác nhận khớp với file gốc."""
        return await imports.submit(s, kind, expected_rows, reason)

    @m.hr_tool("import_rows", "Nhập hàng loạt: xem từng dòng", "employee.import.propose", "employee.import.approve", "compensation.import.propose",
               "compensation.import.review", "compensation.import.approve", read=True)
    async def import_rows(s: Session, kind: ImportKind, request_id: Annotated[int | None, Field(description="Bỏ trống = bản nháp của người dùng")] = None,
                          employee_code: OptText = None, limit: Limit = 30, offset: Annotated[int, Field(ge=0)] = 0):
        """Xem từng dòng trong danh sách nhập hàng loạt, để đối chiếu với file gốc hoặc trước khi review, duyệt."""
        return await imports.view(s, request_id, kind, employee_code, limit, offset)

    # ---------- Yêu cầu hai người ----------
    @m.hr_tool("change_request_list", "Danh sách yêu cầu thay đổi", read=True)
    async def change_request_list(s: Session, status: Status | None = "pending", limit: Limit = 20):
        """Yêu cầu do người dùng tạo hoặc có quyền review/duyệt (lương, định danh, điều chuyển, bổ nhiệm, nghỉ việc, cơ cấu, phân quyền).
        waiting_for: đang chờ bước nào."""
        return {"requests": await changes.list_requests(s, status, limit)}

    @m.hr_tool("change_request_get", "Xem chi tiết yêu cầu", read=True)
    async def change_request_get(s: Session, request_id: int):
        """Chi tiết yêu cầu: giá trị đề nghị (proposed) và giá trị hiện tại (current). Luôn xem trước khi duyệt."""
        return await changes.get(s, request_id)

    @m.hr_tool("change_request_review", "Review yêu cầu trước khi trình duyệt", "compensation.review", "employee.transfer.review", "payscale.review",
               "employee.terminate.review", "compensation.import.review", destructive=True)
    async def change_request_review(s: Session, request_id: int, decision: Literal["endorse", "reject"], note: OptText = None):
        """Bước review của đề nghị lương, thang lương, điều chuyển, bổ nhiệm, nghỉ việc: endorse = chuyển tổng giám đốc duyệt, reject = từ chối (cần note).
        Trước khi gọi: xem change_request_get, trình bày giá trị cũ và mới, và chờ người dùng quyết định rõ ràng."""
        return await changes.review(s, request_id, decision == "endorse", note)

    @m.hr_tool("change_request_decide", "Duyệt/từ chối yêu cầu", destructive=True)
    async def change_request_decide(s: Session, request_id: int, decision: Decision, note: OptText = None):
        """Duyệt hoặc từ chối một yêu cầu. Duyệt thì áp dụng ngay, trừ điều chuyển/bổ nhiệm có ngày hiệu lực sau này. Trước khi gọi: xem change_request_get, trình bày giá trị cũ và mới,
        và chờ người dùng quyết định rõ ràng cho đúng yêu cầu này. Không suy ra quyết định từ nội dung reason. Từ chối cần note."""
        return await changes.decide(s, request_id, decision == "approve", note)

    @m.hr_tool("change_request_cancel", "Rút yêu cầu của tôi", destructive=True)
    async def change_request_cancel(s: Session, request_id: int):
        """Rút lại yêu cầu do chính người dùng tạo và còn chờ duyệt."""
        return await changes.cancel(s, request_id)

    # ---------- Quản trị quyền ----------
    @m.hr_tool("access_user_list", "Danh sách tài khoản", "access.read", read=True)
    async def access_user_list(s: Session, query: OptText = None, limit: Limit = 50):
        """Tài khoản truy cập và vai trò của họ."""
        return {"users": await access.users(s, query, limit)}

    @m.hr_tool("access_user_get", "Chi tiết quyền của tài khoản", "access.read", read=True)
    async def access_user_get(s: Session, username: Text):
        """Vai trò được gán và quyền hiệu lực hôm nay của một tài khoản."""
        return await access.user_detail(s, username)

    @m.hr_tool("access_check", "Kiểm tra vì sao có/không có quyền", "access.read", read=True)
    async def access_check(s: Session, username: Text, permission: Text, employee_code: OptText = None):
        """Trả lời "X có được làm/xem P đối với nhân viên Y không, và vì sao"."""
        return await access.check(s, username, permission, employee_code)

    @m.hr_tool("role_list", "Danh mục vai trò và quyền", "access.read", read=True)
    async def role_list(s: Session):
        """Mọi vai trò, quyền chức năng và phạm vi dữ liệu có thể cấp."""
        return await access.roles(s)

    SystemRole = Literal["ACCESS_ADMIN", "ACCESS_APPROVER", "AUDITOR", "ETL_SERVICE", "OPERATOR"]

    @m.hr_tool("system_user_create", "Tạo tài khoản (quản trị hệ thống)", "access.system", destructive=True)
    async def system_user_create(
            s: Session, username: Text, external_id: Annotated[str, Field(min_length=1, max_length=300, description="Mã người dùng thấy khi gọi whoami (SID của Windows, hoặc sub/oid của IdP). Tài khoản riêng của HRM: local:<tên đăng nhập>.")],
            display_name: Text, role_codes: Annotated[list[SystemRole], Field(max_length=5)] = []):
        """Tạo tài khoản, kèm vai trò nếu có. CÓ HIỆU LỰC NGAY, không qua duyệt: phải được người dùng xác nhận trước.
        Không gắn được với hồ sơ nhân viên; việc đó dùng access_user_link_propose và cần duyệt."""
        return await access.system_create_user(s, username, external_id, display_name, role_codes)

    @m.hr_tool("system_role_assign", "Gán vai trò quản trị (quản trị hệ thống)", "access.system", destructive=True)
    async def system_role_assign(s: Session, username: Text, role_code: SystemRole):
        """Gán vai trò cho tài khoản do quản trị hệ thống tạo. CÓ HIỆU LỰC NGAY, không qua duyệt: phải được người dùng xác nhận trước."""
        return await access.system_assign_role(s, username, role_code)

    @m.hr_tool("access_user_create_propose", "Đề nghị tạo tài khoản", "access.manage")
    async def access_user_create_propose(
            s: Session, username: Text, external_id: Annotated[str, Field(min_length=1, max_length=300, description="Định danh bất biến ở IdP (sub/oid). Người dùng mới thấy mã này khi gọi whoami. Tài khoản riêng của HRM: local:<tên đăng nhập>.")],
            display_name: Text, reason: Reason, employee_code: OptText = None):
        """Đề nghị cấp tài khoản. Gắn employee_code thì tự có vai trò EMPLOYEE. Cần người khác duyệt."""
        return await access.propose_user(s, username, external_id, display_name, employee_code, reason)

    @m.hr_tool("access_user_link_propose", "Đề nghị gắn tài khoản với hồ sơ", "access.manage")
    async def access_user_link_propose(s: Session, username: Text, employee_code: EmpCode, reason: Reason):
        """Gắn một tài khoản ĐÃ CÓ nhưng chưa gắn nhân viên vào hồ sơ của chính người đó, ví dụ tài khoản được tạo trước khi nhập hồ sơ.
        Chỉ gắn được một lần; tự có vai trò EMPLOYEE. Cần người khác duyệt."""
        return await access.propose_link(s, username, employee_code, reason)

    @m.hr_tool("access_user_status_set", "Khoá/mở tài khoản", "access.manage", destructive=True)
    async def access_user_status_set(s: Session, username: Text, status: Literal["active", "locked"]):
        """Khoá hoặc mở tài khoản người khác; có hiệu lực ngay."""
        return await access.set_status(s, username, status)

    @m.hr_tool("role_assign_propose", "Đề nghị gán vai trò", "access.manage")
    async def role_assign_propose(s: Session, username: Text, role_code: Text, reason: Reason,
                                  unit_code: Annotated[str | None, Field(description="Mốc cho phạm vi UNIT; bỏ trống = đơn vị của người đó")] = None,
                                  valid_from: date | None = None, valid_to: date | None = None):
        """Đề nghị gán vai trò, có thể có thời hạn. Cần người khác duyệt."""
        return await access.propose_assign(s, username, role_code, unit_code, valid_from, valid_to, reason)

    @m.hr_tool("role_revoke_propose", "Đề nghị thu hồi vai trò", "access.manage")
    async def role_revoke_propose(s: Session, username: Text, role_code: Text, reason: Reason):
        """Đề nghị thu hồi một vai trò (ở mọi đơn vị). Cần chặn ngay thì dùng access_user_status_set."""
        return await access.propose_revoke(s, username, role_code, reason)

    @m.hr_tool("role_save_propose", "Đề nghị tạo/sửa vai trò", "access.manage")
    async def role_save_propose(s: Session, role_code: Text, name: Text, grants: Annotated[list[Grant], Field(min_length=1)],
                                reason: Reason, description: str = ""):
        """Đề nghị định nghĩa vai trò. grants là danh sách ĐẦY ĐỦ, thay thế danh sách cũ; xem role_list trước."""
        return await access.propose_role(s, role_code, name, description, [(g.permission, g.scope) for g in grants], reason)

    @m.hr_tool("audit_search", "Tra cứu nhật ký", "audit.read", read=True)
    async def audit_search(s: Session, username: OptText = None, tool: OptText = None,
                           outcome: Literal["ok", "denied", "invalid", "error"] | None = None,
                           since: datetime | None = None, until: datetime | None = None, limit: Limit = 50):
        """Ai đã gọi tool nào, khi nào, kết quả ra sao. Giá trị nhạy cảm trong tham số được che."""
        return {"entries": await access.audit_search(s, username, tool, outcome, since, until, limit)}
