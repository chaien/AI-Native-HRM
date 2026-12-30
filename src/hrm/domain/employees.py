"""Hồ sơ nhân viên, hợp đồng, lương."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from psycopg import sql

from . import appraisal, changes, moves
from .context import Denied, DomainError, Session

BASIC = """e.code, e.full_name, e.work_email, e.job_title, u.code AS unit_code, u.name AS unit_name,
  hr.employee_label(e.manager_id) AS manager, e.hire_date, e.termination_date,
  CASE WHEN e.termination_date < current_date THEN 'terminated' WHEN e.hire_date > current_date THEN 'upcoming'
       ELSE 'active' END AS status"""


async def search(s: Session, query: str | None, unit_code: str | None, include_terminated: bool,
                 limit: int, offset: int) -> dict:
    unit = (await s.unit(unit_code))["id"] if unit_code else None
    like = "%" + query.strip().replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%" if query else None
    rows = await s.all(
        f"""WITH RECURSIVE t AS (SELECT %s::uuid AS id UNION
               SELECT c.id FROM hr.org_units c JOIN t ON c.parent_id = t.id)
            SELECT {BASIC}, count(*) OVER () AS total
            FROM hr.employees e LEFT JOIN hr.org_units u ON u.id = e.org_unit_id
            WHERE (%s::uuid IS NULL OR e.org_unit_id IN (SELECT id FROM t))
              AND (%s::text IS NULL OR e.full_name ILIKE %s OR e.code ILIKE %s OR e.job_title ILIKE %s OR e.work_email ILIKE %s)
              AND (%s OR e.termination_date IS NULL OR e.termination_date >= current_date)
            ORDER BY e.code LIMIT %s OFFSET %s""",
        unit, unit, like, like, like, like, like, include_terminated, limit, offset)
    total = rows[0]["total"] if rows else 0
    for r in rows:
        del r["total"]
    return {"total_in_your_scope": total, "employees": rows}


# nhóm dữ liệu -> (quyền xem, câu lệnh)
SECTIONS = {
    "personal": ("employee.personal.read",
                 "SELECT date_of_birth, gender, phone, personal_email, address FROM hr.employee_personal WHERE employee_id=%s"),
    "identity": ("employee.identity.read",
                 "SELECT national_id, tax_code, social_insurance_no, bank_name, bank_account FROM hr.employee_identity WHERE employee_id=%s"),
    "contracts": ("contract.read",
                  "SELECT contract_no, contract_type, start_date, end_date FROM hr.contracts WHERE employee_id=%s ORDER BY start_date DESC"),
    "compensation": ("compensation.read",
                     """SELECT base_salary, allowance, position_allowance, grade, step, currency, effective_from FROM hr.compensation
                        WHERE employee_id=%s ORDER BY effective_from DESC"""),
}


async def get(s: Session, code: str | None, include: list[str]) -> dict:
    if code is None:
        if not s.employee_id:
            raise DomainError("Tài khoản của bạn không gắn với hồ sơ nhân viên; hãy nêu mã nhân viên.")
        code = (await s.one("SELECT code FROM hr.employees WHERE id=%s", s.employee_id) or {}).get("code", "")
    emp = await s.employee(code)
    out = await s.one(f"SELECT {BASIC} FROM hr.employees e LEFT JOIN hr.org_units u ON u.id=e.org_unit_id WHERE e.id=%s", emp["id"])
    withheld = []
    for name in dict.fromkeys(include):
        perm, q = SECTIONS[name]
        # Phân biệt "không có dữ liệu" với "không được xem"
        if not (await s.one("SELECT hr.can(%s,%s) AS ok", perm, emp["id"]))["ok"]:
            withheld.append(name)
            continue
        rows = await s.all(q, emp["id"])
        out[name] = rows if name in ("contracts", "compensation") else (rows[0] if rows else None)
    if withheld:
        out["withheld_no_permission"] = withheld
    return out


async def create(s: Session, full_name: str, job_title: str, unit_code: str, hire_date: date, work_email: str | None,
                 manager_code: str | None, personal: dict) -> dict:
    s.require("employee.create")
    unit = await s.unit(unit_code)
    if not await s.one("SELECT 1 FROM hr.visible_units('employee.create') v WHERE v = %s", unit["id"]):
        raise Denied(f"Bạn không được tạo nhân viên trong đơn vị {unit['code']}.")
    manager = (await s.employee(manager_code))["id"] if manager_code else None
    eid = uuid4()
    code = (await s.one("SELECT hr.next_employee_code() AS c"))["c"]
    await s.run(
        """INSERT INTO hr.employees(id, code, full_name, work_email, job_title, org_unit_id, manager_id, hire_date)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        eid, code, full_name.strip(), work_email, job_title, unit["id"], manager, hire_date)
    if personal:
        await _write_personal(s, eid, personal)
    return {"code": code, "full_name": full_name, "unit_code": unit["code"], "result": "created"}


async def _write_personal(s: Session, eid, values: dict) -> None:
    cols = [sql.Identifier(c) for c in values]
    # UPDATE trước, INSERT sau: hai thao tác có chính sách RLS khác nhau
    n = (await s.conn.execute(
        sql.SQL("UPDATE hr.employee_personal SET updated_at=now(), {} WHERE employee_id=%s").format(
            sql.SQL(",").join(sql.SQL("{}=%s").format(c) for c in cols)), [*values.values(), eid])).rowcount
    if not n:
        await s.conn.execute(
            sql.SQL("INSERT INTO hr.employee_personal(employee_id,{}) VALUES (%s{})").format(
                sql.SQL(",").join(cols), sql.SQL(",%s") * len(cols)), [eid, *values.values()])


async def update(s: Session, code: str, basic: dict, personal: dict) -> dict:
    if not basic and not personal:
        raise DomainError("Không có trường nào để cập nhật.")
    if basic:
        emp = await s.employee(code, "employee.write")
        cols = sql.SQL(",").join(sql.SQL("{}=%s").format(sql.Identifier(c)) for c in basic)
        changes.must((await s.conn.execute(sql.SQL("UPDATE hr.employees SET {} WHERE id=%s").format(cols),
                                           [*basic.values(), emp["id"]])).rowcount)
    if personal:
        emp = await s.employee(code, "employee.personal.write")
        await _write_personal(s, emp["id"], personal)
    return {"code": emp["code"], "updated_fields": [*basic, *personal]}


# ----- Định danh / ngân hàng -----
async def propose_identity(s: Session, code: str, values: dict, reason: str) -> dict:
    if not values:
        raise DomainError("Không có trường nào để cập nhật.")
    emp = await s.employee(code, "employee.identity.propose")
    return await changes.propose(s, "identity_update", f"Sửa {', '.join(values)} của {emp['code']}", values, reason, emp["id"])


@changes.applier("identity_update")
async def _apply_identity(s: Session, req: dict) -> None:
    v, eid = req["payload"], req["target_employee_id"]
    cols = [sql.Identifier(c) for c in v]
    n = (await s.conn.execute(
        sql.SQL("UPDATE hr.employee_identity SET updated_at=now(), {} WHERE employee_id=%s").format(
            sql.SQL(",").join(sql.SQL("{}=%s").format(c) for c in cols)), [*v.values(), eid])).rowcount
    if not n:
        await s.conn.execute(
            sql.SQL("INSERT INTO hr.employee_identity(employee_id,{}) VALUES (%s{})").format(
                sql.SQL(",").join(cols), sql.SQL(",%s") * len(cols)), [eid, *v.values()])


# ----- Lương -----
async def propose_compensation(s: Session, code: str, base_salary: Decimal | None, grade: str | None, step: int | None, allowance: Decimal,
                               position_allowance: Decimal | None, effective_from: date, reason: str) -> dict:
    emp = await s.employee(code, "compensation.propose")
    if effective_from < emp["hire_date"]:
        raise DomainError("Ngày hiệu lực trước ngày vào làm.")
    if (grade is None) != (step is None) or (grade is None) == (base_salary is None):
        raise DomainError("Nêu lương cơ bản (base_salary), HOẶC cả ngạch và bậc (grade, step) để lấy lương theo thang.")
    if grade:
        grade, base_salary = await moves.grade_salary(s, grade, step, effective_from)
    now = await s.one("SELECT * FROM hr.compensation WHERE employee_id=%s AND effective_from<=%s ORDER BY effective_from DESC LIMIT 1", emp["id"], effective_from)
    if position_allowance is None:
        position_allowance = now["position_allowance"] if now else Decimal(0)
    if position_allowance > allowance:
        raise DomainError(f"Tổng phụ cấp phải gồm cả phụ cấp chức vụ ({position_allowance:,.0f}).")
    r = await changes.propose(
        s, "compensation_change", f"Thay đổi lương của {emp['code']} từ {effective_from}",
        {"base_salary": str(base_salary), "allowance": str(allowance), "position_allowance": str(position_allowance), "grade": grade, "step": step,
         "currency": "VND", "effective_from": effective_from.isoformat()}, reason, emp["id"])
    return r | {"base_salary": base_salary, "current": {k: now[k] for k in ("base_salary", "allowance", "position_allowance", "grade", "step")} if now else None,
                "recent_appraisals": await appraisal.recent(s, emp["id"])}


@changes.applier("compensation_change")
async def _apply_compensation(s: Session, req: dict) -> None:
    p = req["payload"]
    await s.run("""INSERT INTO hr.compensation(employee_id, base_salary, allowance, position_allowance, grade, step, currency, effective_from, change_request_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                req["target_employee_id"], p["base_salary"], p["allowance"], p.get("position_allowance", 0), p.get("grade"), p.get("step"),
                p["currency"], p["effective_from"], req["id"])


# ----- Hợp đồng -----
async def add_contract(s: Session, code: str, contract_no: str, contract_type: str, start: date, end: date | None) -> dict:
    emp = await s.employee(code, "contract.write")
    if emp["id"] == s.employee_id:
        raise Denied("Không được tự lập hợp đồng cho chính mình.")
    await s.run("""INSERT INTO hr.contracts(contract_no, employee_id, contract_type, start_date, end_date, created_by)
                   VALUES (%s,%s,%s,%s,%s,%s)""", contract_no, emp["id"], contract_type, start, end, s.user_id)
    return {"contract_no": contract_no, "employee": emp["code"], "result": "created"}


# ----- Báo cáo: số liệu tính trên các dòng RLS cho phép -----
async def report(s: Session, kind: str, days: int) -> dict:
    s.require("report.read")
    active = "e.hire_date <= current_date AND (e.termination_date IS NULL OR e.termination_date >= current_date)"
    if kind == "headcount":
        rows = await s.all(f"""SELECT u.code AS unit_code, u.name AS unit_name, count(*) AS headcount
            FROM hr.employees e JOIN hr.org_units u ON u.id=e.org_unit_id WHERE {active} GROUP BY 1,2 ORDER BY 1""")
    elif kind == "payroll_cost":
        s.require("compensation.read")
        rows = await s.all(f"""SELECT u.code AS unit_code, count(*) AS employees_with_salary,
              sum(c.base_salary) AS base_salary, sum(c.allowance) AS allowance, c.currency
            FROM hr.employees e JOIN hr.org_units u ON u.id=e.org_unit_id
            JOIN LATERAL (SELECT * FROM hr.compensation x WHERE x.employee_id=e.id AND x.effective_from <= current_date
                          ORDER BY x.effective_from DESC LIMIT 1) c ON true
            WHERE {active} GROUP BY u.code, c.currency ORDER BY 1""")
    else:  # contracts_expiring: hợp đồng mới nhất của mỗi người sắp hết hạn
        s.require("contract.read")
        rows = await s.all(f"""SELECT e.code, e.full_name, c.contract_no, c.contract_type, c.end_date
            FROM hr.employees e JOIN LATERAL (SELECT * FROM hr.contracts x WHERE x.employee_id=e.id
                 ORDER BY x.start_date DESC LIMIT 1) c ON true
            WHERE {active} AND c.end_date BETWEEN current_date AND current_date + %s::int ORDER BY c.end_date""", days)
    return {"report": kind, "note": "Chỉ gồm nhân viên trong phạm vi dữ liệu của bạn.", "rows": rows}
