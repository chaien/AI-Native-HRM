"""Nghỉ phép."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from .changes import must
from .context import NOT_FOUND, Denied, DomainError, Session


async def _entitled(s: Session, emp: dict, lt: dict, year: int) -> Decimal | None:
    row = await s.one("SELECT days FROM hr.leave_entitlements WHERE employee_id=%s AND leave_type=%s AND year=%s",
                      emp["id"], lt["code"], year)
    if row:
        return row["days"]
    if lt["annual_days"] is None:
        return None
    if year < emp["hire_date"].year:
        return Decimal(0)
    days = Decimal(lt["annual_days"])
    if lt["prorated"]:
        # Chính sách mặc định: +1 ngày mỗi 3 năm thâm niên; năm đầu tính theo số tháng làm việc
        years = year - emp["hire_date"].year
        days += years // 3
        if years == 0:
            days = (days * (13 - emp["hire_date"].month) / 12).quantize(Decimal(1), ROUND_HALF_UP)
    return days


async def _type(s: Session, code: str) -> dict:
    lt = await s.one("SELECT * FROM hr.leave_types WHERE code=%s", code)
    if not lt:
        raise DomainError(f"Không có loại nghỉ '{code}'.")
    return lt


async def _usage(s: Session, emp: dict, lt: dict, year: int) -> dict:
    u = await s.one(
        """SELECT coalesce(sum(working_days) FILTER (WHERE status='approved'),0) AS approved,
                  coalesce(sum(working_days) FILTER (WHERE status='pending'),0) AS pending
           FROM hr.leave_requests WHERE employee_id=%s AND leave_type=%s AND extract(year FROM start_date)=%s""",
        emp["id"], lt["code"], year)
    total = await _entitled(s, emp, lt, year)
    return {"leave_type": lt["code"], "name": lt["name"], "entitled": total, "used_approved": u["approved"],
            "pending": u["pending"], "remaining": None if total is None else total - u["approved"] - u["pending"]}


async def _subject(s: Session, code: str | None, perm: str) -> dict:
    if code:
        return await s.employee(code, perm)
    s.require(perm)
    emp = await s.one("SELECT * FROM hr.employees WHERE id=%s", s.employee_id)
    if not emp:
        raise DomainError("Tài khoản của bạn không gắn với hồ sơ nhân viên; hãy nêu mã nhân viên.")
    return emp


async def balance(s: Session, code: str | None, year: int) -> dict:
    emp = await _subject(s, code, "leave.read")
    types = await s.all("SELECT * FROM hr.leave_types ORDER BY code")
    return {"employee": emp["code"], "year": year, "balances": [await _usage(s, emp, t, year) for t in types]}


async def request(s: Session, code: str | None, leave_type: str, start: date, end: date, reason: str | None) -> dict:
    emp = await _subject(s, code, "leave.request")
    lt = await _type(s, leave_type)
    if end < start:
        raise DomainError("Ngày kết thúc trước ngày bắt đầu.")
    if start.year != end.year:
        raise DomainError("Đơn nghỉ qua hai năm: hãy tách thành hai đơn theo từng năm.")
    if start < emp["hire_date"] or (emp["termination_date"] and end > emp["termination_date"]):
        raise DomainError("Khoảng nghỉ nằm ngoài thời gian làm việc.")
    # Tuần tự hoá theo nhân viên để hai đơn đồng thời không vượt quỹ
    await s.one("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", f"leave:{emp['id']}")
    days = (await s.one(
        "SELECT hr.count_working_days(%s, %s, %s) AS n", emp["id"], start, end))["n"]
    if not days:
        raise DomainError("Khoảng nghỉ không có ngày làm việc nào.")
    remaining = (await _usage(s, emp, lt, start.year))["remaining"]
    if remaining is not None and days > remaining:
        raise DomainError(f"Vượt quỹ nghỉ: cần {days} ngày, còn {remaining} ngày.")
    row = await s.one(
        """INSERT INTO hr.leave_requests(employee_id, leave_type, start_date, end_date, working_days, reason)
           VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""", emp["id"], leave_type, start, end, days, reason)
    return {"leave_id": row["id"], "status": "pending", "working_days": days,
            "remaining_after": None if remaining is None else remaining - days}


async def list_requests(s: Session, code: str | None, status: str | None, limit: int) -> list[dict]:
    emp = (await s.employee(code, "leave.read"))["id"] if code else None
    return await s.all(
        """SELECT l.id AS leave_id, hr.employee_label(l.employee_id) AS employee, l.leave_type, l.start_date, l.end_date,
             l.working_days, l.reason, l.status, hr.user_label(l.decided_by) AS decided_by, l.decision_note,
             (l.status='pending' AND l.employee_id IS DISTINCT FROM hr.my_employee_id()
              AND hr.can('leave.approve', l.employee_id)) AS you_can_decide
           FROM hr.leave_requests l WHERE (%s::uuid IS NULL OR l.employee_id=%s) AND (%s::text IS NULL OR l.status=%s)
           ORDER BY l.id DESC LIMIT %s""", emp, emp, status, status, limit)


async def decide(s: Session, leave_id: int, approve: bool, note: str | None) -> dict:
    s.require("leave.approve")
    row = await s.one("SELECT * FROM hr.leave_requests WHERE id=%s", leave_id)
    if not row:
        raise Denied(NOT_FOUND)
    if row["employee_id"] == s.employee_id:
        raise Denied("Không được tự duyệt đơn nghỉ của chính mình.")
    if row["status"] != "pending":
        raise DomainError(f"Đơn đang ở trạng thái {row['status']}.")
    if not approve and not (note or "").strip():
        raise DomainError("Cần ghi lý do khi từ chối.")
    status = "approved" if approve else "rejected"
    must(await s.run("""UPDATE hr.leave_requests SET status=%s, decided_by=%s, decided_at=now(), decision_note=%s
                        WHERE id=%s AND status='pending'""", status, s.user_id, note, leave_id))
    return {"leave_id": leave_id, "status": status}


async def cancel(s: Session, leave_id: int) -> dict:
    if not await s.run(
        """UPDATE hr.leave_requests SET status='cancelled' WHERE id=%s AND employee_id=%s
           AND (status='pending' OR (status='approved' AND start_date > current_date))""", leave_id, s.employee_id):
        raise DomainError("Chỉ huỷ được đơn của chính bạn đang chờ duyệt, hoặc đã duyệt nhưng chưa tới ngày nghỉ.")
    return {"leave_id": leave_id, "status": "cancelled"}


async def set_entitlement(s: Session, code: str, leave_type: str, year: int, days: Decimal) -> dict:
    emp = await s.employee(code, "leave.manage")
    await _type(s, leave_type)
    await s.run("""INSERT INTO hr.leave_entitlements VALUES (%s,%s,%s,%s)
                   ON CONFLICT (employee_id, leave_type, year) DO UPDATE SET days=excluded.days""",
                emp["id"], leave_type, year, days)
    return {"employee": emp["code"], "leave_type": leave_type, "year": year, "entitled": days}


async def set_holiday(s: Session, day: date, name: str) -> dict:
    s.require("leave.manage")
    await s.run("INSERT INTO hr.holidays VALUES (%s,%s) ON CONFLICT (day) DO UPDATE SET name=excluded.name", day, name)
    return {"day": day, "name": name, "note": "Áp dụng cho đơn nghỉ tạo sau thời điểm này."}
