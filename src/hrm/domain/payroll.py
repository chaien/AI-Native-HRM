"""Chặng 4: trả lương. Phép tính nằm trong hr.payroll_calculate (database); ở đây là quy trình và cách trình bày."""

from datetime import date
from decimal import Decimal

from . import changes
from .changes import must
from .context import Denied, DomainError, Session

NOTES = ["Tiền làm thêm giờ CHƯA được tính.", "Vào sau 8:30, ra trước 16:30 hoặc thiếu một lần chấm mà giải trình không được duyệt: trừ nửa công. "
         "Vi phạm cả hai mốc hoặc vắng mà không có phép được duyệt: trừ một công."]
CLEAR = """submitted_by=NULL, submitted_at=NULL, reviewed_by=NULL, reviewed_at=NULL, review_note=NULL,
  approved_by=NULL, approved_at=NULL, approval_note=NULL"""


async def _step(s: Session, step: str) -> None:
    s.require(f"payroll.{step}")
    if not (await s.one("SELECT hr.payroll_step(%s) AS ok", step))["ok"]:
        raise Denied("Bước này cần quyền trên toàn công ty.")


async def _lock(s: Session, month: date, *status: str) -> dict:
    p = await s.one("SELECT * FROM hr.payroll_periods WHERE month=%s FOR UPDATE", month)
    if not p:
        raise DomainError("Chưa có bảng lương của tháng này; chuyên viên lương cần chạy payroll_calculate.")
    if p["status"] not in status:
        raise DomainError(f"Chưa đúng bước: bảng lương đang ở trạng thái {p['status']}.")
    return p


async def calculate(s: Session, month: date) -> dict:
    await _step(s, "prepare")
    await s.run("SELECT hr.payroll_calculate(%s)", month)
    return await get(s, month)


async def periods(s: Session, limit: int) -> list[dict]:
    s.require("payroll.read")
    return await s.all("""SELECT to_char(month,'YYYY-MM') AS month, from_date, to_date, pay_by, status, paid_on
                          FROM hr.payroll_periods ORDER BY month DESC LIMIT %s""", limit)


async def get(s: Session, month: date) -> dict:
    s.require("payroll.read")
    p = await s.one(
        """SELECT to_char(month,'YYYY-MM') AS month, from_date, to_date, pay_by, status, warnings, policy_from, calculated_at,
             hr.user_label(submitted_by) AS submitted_by, hr.user_label(reviewed_by) AS reviewed_by, review_note,
             hr.user_label(approved_by) AS approved_by, approval_note, hr.user_label(returned_by) AS last_returned_by, return_note, paid_on
           FROM hr.payroll_periods WHERE month=%s""", month)
    if not p:
        raise DomainError("Chưa có bảng lương của tháng này.")
    totals = """SELECT count(*) AS employees, coalesce(sum(gross),0) AS gross, coalesce(sum(ee_social+ee_health+ee_unemployment),0) AS employee_insurance,
      coalesce(sum(tax),0) AS tax, coalesce(sum(net),0) AS net, coalesce(sum(er_insurance),0) AS employer_insurance,
      coalesce(sum(gross+er_insurance),0) AS company_cost, count(*) FILTER (WHERE cardinality(blockers)>0) AS employees_with_blockers,
      count(*) FILTER (WHERE cardinality(warnings)>0) AS employees_with_warnings FROM hr.payroll_lines WHERE month="""
    p["totals"] = await s.one(totals + "%s", month)
    prev = await s.one(totals + "(%s::date - interval '1 month')::date", month)
    p["previous_month_totals"] = prev if prev["employees"] else None
    p["by_unit"] = await s.all(
        """SELECT u.code AS unit_code, u.name AS unit_name, count(*) AS employees, sum(l.gross) AS gross, sum(l.net) AS net
           FROM hr.payroll_lines l JOIN hr.org_units u ON u.id=l.org_unit_id WHERE l.month=%s GROUP BY 1,2 ORDER BY 1""", month)
    p["separate_settlements"] = await s.one("SELECT count(*) AS employees, coalesce(sum(net_total),0) AS net FROM hr.final_settlements WHERE month=%s", month)
    p["notes"] = NOTES
    return p


LINE = """l.standard_days, l.paid_days, l.worked_days, l.paid_leave_days, l.holiday_days, l.half_days AS half_deducted_days,
  l.lost_days AS full_deducted_days, l.base_salary, l.allowance, l.base_pay, l.allowance_pay,
  l.gross, l.insurance_salary, l.ee_social, l.ee_health, l.ee_unemployment, l.tax_method, l.dependents, l.deductions, l.taxable, l.tax, l.net,
  l.late_early_minutes, round(l.overtime_minutes/60.0, 2) AS overtime_hours_not_paid"""


async def lines(s: Session, month: date, code: str | None, unit_code: str | None, only_issues: bool, limit: int, offset: int) -> dict:
    s.require("payroll.read")
    emp = (await s.employee(code, "payroll.read"))["id"] if code else None
    unit = (await s.unit(unit_code))["id"] if unit_code else None
    rows = await s.all(
        f"""SELECT hr.employee_label(l.employee_id) AS employee, {LINE}, l.er_insurance, prev.net AS previous_net, l.blockers, l.warnings,
              count(*) OVER () AS total
            FROM hr.payroll_lines l LEFT JOIN hr.payroll_lines prev ON prev.employee_id=l.employee_id AND prev.month=(l.month - interval '1 month')::date
            WHERE l.month=%s AND (%s::uuid IS NULL OR l.employee_id=%s) AND (%s::uuid IS NULL OR l.org_unit_id IN (
                WITH RECURSIVE t AS (SELECT %s::uuid AS id UNION SELECT c.id FROM hr.org_units c JOIN t ON c.parent_id=t.id) SELECT id FROM t))
              AND (NOT %s OR cardinality(l.blockers) + cardinality(l.warnings) > 0)
            ORDER BY cardinality(l.blockers) > 0 DESC, 1 LIMIT %s OFFSET %s""",
        month, emp, emp, unit, unit, only_issues, limit, offset)
    total = rows[0]["total"] if rows else 0
    for r in rows:
        del r["total"]
    return {"total": total, "lines": rows, "notes": NOTES}


async def submit(s: Session, month: date) -> dict:
    await _step(s, "prepare")
    await _lock(s, month, "draft")
    q = "SELECT hr.payroll_fingerprint(%s) AS f"
    before = await s.one(q, month)
    await s.run("SELECT hr.payroll_calculate(%s)", month)
    if await s.one(q, month) != before:
        raise DomainError("Dữ liệu công, phép hoặc lương đã thay đổi kể từ lần tính gần nhất. Hãy chạy lại payroll_calculate và xem lại trước khi trình.")
    bad = await s.one("SELECT count(*) AS n, count(*) FILTER (WHERE cardinality(blockers)>0) AS b FROM hr.payroll_lines WHERE month=%s", month)
    if not bad["n"]:
        raise DomainError("Bảng lương không có nhân viên nào.")
    if bad["b"]:
        raise DomainError(f"Còn {bad['b']} nhân viên có lỗi phải xử lý trước khi trình; xem payroll_lines với only_issues=true.")
    must(await s.run("UPDATE hr.payroll_periods SET status='submitted', submitted_by=%s, submitted_at=now() WHERE month=%s", s.user_id, month))
    return await get(s, month) | {"next_step": "CHƯA được duyệt. Dữ liệu công, phép, lương của kỳ đã khoá. Chờ giám đốc nhân sự review."}


async def _return(s: Session, month: date, note: str | None) -> dict:
    if not (note or "").strip():
        raise DomainError("Cần ghi lý do khi trả lại.")
    must(await s.run(f"UPDATE hr.payroll_periods SET status='draft', {CLEAR}, returned_by=%s, returned_at=now(), return_note=%s WHERE month=%s",
                     s.user_id, note, month))
    return {"month": f"{month:%Y-%m}", "status": "draft", "next_step": "Đã mở khoá dữ liệu của kỳ để sửa, tính lại và trình lại."}


async def recall(s: Session, month: date, note: str) -> dict:
    await _step(s, "prepare")
    if (await _lock(s, month, "submitted"))["submitted_by"] != s.user_id:
        raise Denied("Chỉ người trình mới rút lại được.")
    return await _return(s, month, note)


async def review(s: Session, month: date, decision: str, note: str | None) -> dict:
    await _step(s, "review")
    p = await _lock(s, month, "submitted")
    if decision == "return":
        return await _return(s, month, note)
    if p["submitted_by"] == s.user_id:
        raise Denied("Người trình không được đồng thời là người review.")
    must(await s.run("UPDATE hr.payroll_periods SET status='reviewed', reviewed_by=%s, reviewed_at=now(), review_note=%s WHERE month=%s",
                     s.user_id, note, month))
    return {"month": f"{month:%Y-%m}", "status": "reviewed", "next_step": "Chờ tổng giám đốc duyệt."}


async def approve(s: Session, month: date, decision: str, note: str | None) -> dict:
    await _step(s, "approve")
    p = await _lock(s, month, "reviewed")
    if decision == "return":
        return await _return(s, month, note)
    if s.user_id in (p["submitted_by"], p["reviewed_by"]):
        raise Denied("Người trình hoặc review không được đồng thời là người duyệt.")
    must(await s.run("UPDATE hr.payroll_periods SET status='approved', approved_by=%s, approved_at=now(), approval_note=%s WHERE month=%s",
                     s.user_id, note, month))
    return {"month": f"{month:%Y-%m}", "status": "approved", "pay_by": p["pay_by"],
            "next_step": "Nhân viên đã xem được phiếu lương. Hệ thống KHÔNG tự chuyển tiền."}


async def payment_list(s: Session, month: date, limit: int, offset: int) -> dict:
    await _step(s, "pay")
    p = await s.one("SELECT status, pay_by, warnings FROM hr.payroll_periods WHERE month=%s", month)
    if not p or p["status"] not in ("approved", "paid"):
        raise DomainError("Chỉ lấy được danh sách chuyển khoản sau khi tổng giám đốc duyệt.")
    rows = await s.all(
        """SELECT hr.employee_label(l.employee_id) AS employee, b.bank_name, b.bank_account, l.net AS amount
           FROM hr.payroll_lines l JOIN hr.payroll_bank_accounts(%s) b USING (employee_id) WHERE l.month=%s AND l.net > 0
           ORDER BY b.bank_account IS NOT NULL, 1 LIMIT %s OFFSET %s""", month, month, limit, offset)
    t = await s.one("SELECT count(*) AS n, coalesce(sum(net),0) AS amount FROM hr.payroll_lines WHERE month=%s AND net > 0", month)
    return {"status": p["status"], "pay_by": p["pay_by"], "warnings": p["warnings"], "total_payments": t["n"], "total_amount": t["amount"], "payments": rows}


async def mark_paid(s: Session, month: date, paid_on: date) -> dict:
    await _step(s, "pay")
    p = await _lock(s, month, "approved")
    if not p["approved_at"].date() <= paid_on <= s.today:
        raise DomainError("Ngày trả phải từ ngày duyệt đến hôm nay.")
    must(await s.run("UPDATE hr.payroll_periods SET status='paid', paid_on=%s, paid_marked_by=%s WHERE month=%s", paid_on, s.user_id, month))
    return {"month": f"{month:%Y-%m}", "status": "paid", "paid_on": paid_on, "late": paid_on > p["pay_by"]}


async def payslip(s: Session, month: date | None) -> dict:
    s.require("payslip.read")
    r = await s.one(
        f"""SELECT to_char(p.month,'YYYY-MM') AS month, p.from_date, p.to_date, p.status, p.pay_by, p.paid_on, p.warnings,
              hr.employee_label(l.employee_id) AS employee, {LINE}
            FROM hr.payroll_lines l JOIN hr.payroll_periods p USING (month)
            WHERE l.employee_id=%s AND p.status IN ('approved','paid') AND (%s::date IS NULL OR l.month=%s) ORDER BY l.month DESC LIMIT 1""",
        s.employee_id, month, month)
    if not r:
        raise DomainError("Chưa có phiếu lương nào được duyệt cho bạn trong kỳ này.")
    return r | {"notes": NOTES}


async def my_actions(s: Session) -> list[dict]:
    if not any(p.startswith("payroll.") for p in s.permissions):
        return []
    # Kỳ gần nhất đã chốt; kỳ chưa có bảng lương vẫn phải nhắc
    return await s.all(
        """SELECT to_char(m.month,'YYYY-MM') AS month, coalesce(p.pay_by, m.month + 24) AS pay_by, coalesce(p.pay_by, m.month + 24) < current_date AS overdue,
             CASE coalesce(p.status,'draft') WHEN 'draft' THEN 'Tính và trình bảng lương: payroll_calculate, payroll_submit'
               WHEN 'submitted' THEN 'Review bảng lương: payroll_review' WHEN 'reviewed' THEN 'Duyệt bảng lương: payroll_approve'
               ELSE 'Trả lương và ghi nhận: payroll_payment_list, payroll_mark_paid' END AS action
           FROM (SELECT month FROM hr.payroll_periods WHERE to_date < current_date UNION
                 SELECT date_trunc('month', current_date - 18)::date) m(month) LEFT JOIN hr.payroll_periods p USING (month)
           WHERE hr.payroll_step(CASE coalesce(p.status,'draft') WHEN 'draft' THEN 'prepare' WHEN 'submitted' THEN 'review'
                                 WHEN 'reviewed' THEN 'approve' WHEN 'approved' THEN 'pay' END) ORDER BY 1""")


# ----- Người phụ thuộc -----
async def dependents(s: Session, code: str | None) -> dict:
    code = code or await _my_code(s)
    emp = await s.employee(code, "dependent.read")
    return {"employee": emp["code"], "dependents": await s.all(
        """SELECT id AS dependent_id, full_name, relationship, id_number, to_char(from_month,'YYYY-MM') AS from_month, to_char(to_month,'YYYY-MM') AS to_month
           FROM hr.tax_dependents WHERE employee_id=%s ORDER BY id""", emp["id"])}


async def _my_code(s: Session) -> str:
    return (await s.one("SELECT code FROM hr.employees WHERE id=%s", s.employee_id) or {}).get("code", "")


async def propose_dependent(s: Session, code: str | None, name: str, relationship: str, id_number: str | None, from_month: date, reason: str) -> dict:
    emp = await s.employee(code or await _my_code(s), "dependent.propose")
    return await changes.propose(s, "dependent_add", f"Đăng ký người phụ thuộc cho {emp['code']} từ {from_month:%m/%Y}",
                                 {"full_name": name, "relationship": relationship, "id_number": id_number, "from_month": from_month.isoformat()},
                                 reason, emp["id"])


@changes.applier("dependent_add")
async def _apply_dependent(s: Session, req: dict) -> None:
    p = req["payload"]
    await s.run("""INSERT INTO hr.tax_dependents(employee_id, full_name, relationship, id_number, from_month, change_request_id)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                req["target_employee_id"], p["full_name"], p["relationship"], p["id_number"], p["from_month"], req["id"])


async def propose_dependent_end(s: Session, code: str | None, dependent_id: int, to_month: date, reason: str) -> dict:
    emp = await s.employee(code or await _my_code(s), "dependent.propose")
    d = await s.one("SELECT from_month FROM hr.tax_dependents WHERE id=%s AND employee_id=%s", dependent_id, emp["id"])
    if not d or to_month < d["from_month"]:
        raise DomainError("Không có người phụ thuộc này, hoặc tháng kết thúc trước tháng bắt đầu.")
    return await changes.propose(s, "dependent_end", f"Kết thúc người phụ thuộc #{dependent_id} của {emp['code']} sau {to_month:%m/%Y}",
                                 {"dependent_id": dependent_id, "to_month": to_month.isoformat()}, reason, emp["id"])


@changes.applier("dependent_end")
async def _apply_dependent_end(s: Session, req: dict) -> None:
    must(await s.run("UPDATE hr.tax_dependents SET to_month=%s WHERE id=%s AND employee_id=%s",
                     req["payload"]["to_month"], req["payload"]["dependent_id"], req["target_employee_id"]))


# ----- Tham số theo luật -----
FIELDS = ("reference_salary", "regional_minimum_wage", "personal_deduction", "dependent_deduction", "flat_tax_threshold")


async def policies(s: Session) -> list[dict]:
    return await s.all("SELECT * FROM hr.payroll_policies ORDER BY effective_from DESC LIMIT 10")


async def propose_policy(s: Session, effective: date, legal_basis: str, values: dict[str, Decimal], reason: str) -> dict:
    if not values:
        raise DomainError("Cần ít nhất một tham số thay đổi.")
    if await s.one("SELECT 1 FROM hr.payroll_policies WHERE effective_from >= %s", effective):
        raise DomainError("Đã có bộ tham số hiệu lực từ tháng này hoặc muộn hơn; hãy chọn tháng sau đó.")
    return await changes.propose(s, "payroll_policy", f"Đổi tham số bảo hiểm, thuế từ {effective:%m/%Y}",
                                 {"effective_from": effective.isoformat(), "legal_basis": legal_basis, **{k: str(v) for k, v in values.items()}}, reason)


@changes.applier("payroll_policy")
async def _apply_policy(s: Session, req: dict) -> None:
    p = req["payload"]
    vals = [p.get(f) for f in FIELDS]
    must(await s.run(
        """INSERT INTO hr.payroll_policies
           SELECT %s::date, coalesce(%s::numeric, reference_salary), coalesce(%s::numeric, regional_minimum_wage), cap_multiple,
             ee_social, ee_health, ee_unemployment, er_social, er_health, er_unemployment,
             coalesce(%s::numeric, personal_deduction), coalesce(%s::numeric, dependent_deduction), tax_brackets, flat_tax_rate,
             coalesce(%s::numeric, flat_tax_threshold), %s, %s
           FROM hr.payroll_policies WHERE effective_from < %s::date ORDER BY effective_from DESC LIMIT 1""",
        p["effective_from"], *vals, p["legal_basis"], req["id"], p["effective_from"]))
