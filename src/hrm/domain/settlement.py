"""Quyết toán khi nghỉ việc: lương kỳ cuối và tiền phép chưa nghỉ. Phép tính và quy trình nằm trong hr.settlement_* (database)."""

from datetime import date

from .context import DomainError, Session

NOTES = ["Tiền phép = lương hợp đồng (gồm phụ cấp) của tháng trước liền kề / ngày công tháng đó x số ngày phép chưa nghỉ; miễn thuế trong mức của khoản 3 Điều 113.",
         "Chưa gồm tiền làm thêm giờ, trợ cấp thôi việc và công nợ.", "Người đã nghỉ không còn truy cập hệ thống: cần gửi bảng quyết toán cho họ."]
NEXT = {"draft": "Xem lại rồi trình: settlement_submit.", "submitted": "Chờ giám đốc nhân sự review.", "reviewed": "Chờ tổng giám đốc duyệt.",
        "approved": "Chuyển tiền rồi ghi nhận: settlement_mark_paid. Hệ thống KHÔNG tự chuyển tiền.", "paid": "Đã xong."}
WAGE = ("standard_days", "paid_days", "base_pay", "allowance_pay", "gross", "ee_social", "ee_health", "ee_unemployment", "taxable", "tax", "net")


async def calculate(s: Session, code: str) -> dict:
    s.require("payroll.prepare")
    emp = await s.employee(code, "payroll.read")
    await s.run("SELECT hr.settlement_calculate(%s)", emp["id"])
    return await get(s, code)


async def get(s: Session, code: str) -> dict:
    emp = await s.employee(code, "payroll.read")
    r = await s.one("""SELECT *, to_char(month,'YYYY-MM') AS month, hr.user_label(submitted_by) AS submitted_by, hr.user_label(reviewed_by) AS reviewed_by,
                         hr.user_label(approved_by) AS approved_by, hr.user_label(returned_by) AS last_returned_by FROM hr.final_settlements WHERE employee_id=%s""", emp["id"])
    if not r:
        raise DomainError("Chưa có quyết toán; chuyên viên lương cần chạy settlement_calculate.")
    out = {k: r[k] for k in ("month", "last_day", "due_by", "status", "leave_earned", "leave_used", "leave_days", "leave_month_salary", "leave_month_days", "leave_pay",
                             "net_total", "blockers", "warnings", "submitted_by", "reviewed_by", "approved_by", "last_returned_by", "note", "paid_on")}
    out = {"employee": f"{emp['code']} - {emp['full_name']}", **out, "wages": r["wages"] and {k: r["wages"][k] for k in WAGE}}
    if r["status"] in ("approved", "paid") and "payroll.pay" in s.permissions:
        out["pay_to"] = await s.one("SELECT * FROM hr.settlement_bank(%s)", emp["id"])
    return out | {"next_step": NEXT[r["status"]], "notes": NOTES}


async def step(s: Session, code: str, action: str, note: str | None = None, paid_on: date | None = None) -> dict:
    emp = await s.employee(code, "payroll.read")
    r = await s.one("SELECT hr.settlement_step(%s,%s,%s,%s) AS status", emp["id"], action, note, paid_on)
    return {"employee": emp["code"], "status": r["status"], "next_step": NEXT[r["status"]]}


async def my_actions(s: Session) -> list[dict]:
    if not s.permissions & {"payroll.prepare", "payroll.review", "payroll.approve", "payroll.pay"}:
        return []
    return await s.all(
        """SELECT hr.employee_label(o.employee_id) AS employee, hr.settlement_due(o.last_day) AS due, hr.settlement_due(o.last_day) < current_date AS overdue,
             CASE coalesce(f.status,'draft') WHEN 'draft' THEN 'Tính và trình quyết toán: settlement_calculate, settlement_submit' WHEN 'submitted' THEN 'Review quyết toán: settlement_review'
               WHEN 'reviewed' THEN 'Duyệt quyết toán: settlement_approve' ELSE 'Trả tiền và ghi nhận: settlement_get, settlement_mark_paid' END AS action
           FROM hr.offboardings o LEFT JOIN hr.final_settlements f USING (employee_id)
           WHERE o.last_day <= current_date AND f.status IS DISTINCT FROM 'paid'
             AND CASE coalesce(f.status,'draft') WHEN 'draft' THEN (SELECT hr.payroll_step('prepare')) WHEN 'submitted' THEN (SELECT hr.payroll_step('review'))
                   WHEN 'reviewed' THEN (SELECT hr.payroll_step('approve')) ELSE (SELECT hr.payroll_step('pay')) END
           ORDER BY o.last_day LIMIT 50""")
