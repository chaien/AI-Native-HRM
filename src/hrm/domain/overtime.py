"""Làm thêm giờ: quản lý trực tiếp trình -> giám đốc nhân sự review -> tổng giám đốc duyệt."""

from datetime import date, datetime, time, timedelta

from .changes import must
from .context import NOT_FOUND, Denied, DomainError, Session

# Ngưỡng cảnh báo cho người duyệt (không chặn): giờ làm thêm mỗi tháng / mỗi năm
WARN_MONTH, WARN_YEAR = 40, 200

FLAGS = """(CASE o.status WHEN 'submitted' THEN 'giám đốc nhân sự review' WHEN 'reviewed' THEN 'tổng giám đốc duyệt' END) AS waiting_for,
  (CASE o.status WHEN 'submitted' THEN hr.can_overtime('review', o.id) WHEN 'reviewed' THEN hr.can_overtime('approve', o.id) ELSE false END) AS you_can_act"""


async def submit(s: Session, codes: list[str], day: date, start: time, end: time, reason: str) -> dict:
    s.require("overtime.submit")
    begin = datetime.combine(day, start)
    finish = datetime.combine(day, end)
    if finish <= begin:
        finish += timedelta(days=1)
    if finish - begin > timedelta(hours=12):
        raise DomainError("Một yêu cầu làm thêm tối đa 12 giờ.")
    emps = []
    for code in dict.fromkeys(c.strip().upper() for c in codes):
        emp = await s.employee(code, "overtime.submit")
        if s.employee_id is None or emp["manager_id"] != s.employee_id:
            raise Denied(f"{code}: chỉ quản lý trực tiếp được trình làm thêm giờ.")
        if day < emp["hire_date"] or (emp["termination_date"] and day > emp["termination_date"]):
            raise DomainError(f"{code}: ngày làm thêm nằm ngoài thời gian làm việc.")
        if (await s.one("SELECT hr.overlaps_shift(%s, %s::timestamptz, %s::timestamptz) AS x", emp["id"], begin, finish))["x"]:
            raise DomainError(f"{code}: giờ làm thêm trùng với ca làm việc.")
        emps.append(emp)
    r = await s.one(
        """INSERT INTO hr.overtime_requests(work_date, start_at, end_at, reason, submitted_by)
           VALUES (%s,%s::timestamptz,%s::timestamptz,%s,%s) RETURNING id, start_at < now() AS late""", day, begin, finish, reason, s.user_id)
    for emp in emps:
        await s.run("INSERT INTO hr.overtime_employees(request_id, employee_id) VALUES (%s,%s)", r["id"], emp["id"])
    out = {"overtime_id": r["id"], "status": "submitted", "employees": [e["code"] for e in emps],
           "next_step": "CHƯA được duyệt. Chờ giám đốc nhân sự review, rồi tổng giám đốc duyệt."}
    if r["late"]:
        out["warning"] = "Yêu cầu được trình sau giờ bắt đầu làm thêm; người duyệt sẽ thấy submitted_late = true."
    return out


async def list_requests(s: Session, overtime_id: int | None, status: str | None, limit: int) -> list[dict]:
    s.require("overtime.read")
    rows = await s.all(
        f"""SELECT o.id AS overtime_id, o.work_date, o.start_at, o.end_at, round(extract(epoch FROM o.end_at-o.start_at)/3600, 2) AS hours_each,
              o.reason, o.status, o.submitted_at > o.start_at AS submitted_late, hr.user_label(o.submitted_by) AS submitted_by,
              hr.user_label(o.reviewed_by) AS reviewed_by, o.review_note, hr.user_label(o.approved_by) AS final_decision_by, o.approval_note, {FLAGS}
            FROM hr.overtime_requests o WHERE (%s::bigint IS NULL OR o.id=%s) AND (%s::text IS NULL OR o.status=%s)
            ORDER BY o.id DESC LIMIT %s""", overtime_id, overtime_id, status, status, limit)
    for r in rows:
        # Tổng giờ đã trình/duyệt trong tháng và năm, gồm cả yêu cầu này nếu còn hiệu lực
        r["employees"] = await s.all(
            """SELECT hr.employee_label(e.employee_id) AS employee,
                 round(sum(x.h) FILTER (WHERE date_trunc('month', x.work_date) = date_trunc('month', %s::date)), 2) AS month_hours,
                 round(sum(x.h), 2) AS year_hours
               FROM hr.overtime_employees e LEFT JOIN LATERAL (
                 SELECT q.work_date, extract(epoch FROM q.end_at-q.start_at)/3600 AS h FROM hr.overtime_employees e2
                 JOIN hr.overtime_requests q ON q.id=e2.request_id WHERE e2.employee_id=e.employee_id AND e2.active
                   AND extract(year FROM q.work_date)=extract(year FROM %s::date)) x ON true
               WHERE e.request_id=%s GROUP BY e.employee_id ORDER BY 1""", r["work_date"], r["work_date"], r["overtime_id"])
        warn = [f"{e['employee']}: {e['month_hours'] or 0} giờ/tháng, {e['year_hours'] or 0} giờ/năm" for e in r["employees"]
                if (e["month_hours"] or 0) > WARN_MONTH or (e["year_hours"] or 0) > WARN_YEAR]
        if warn:
            r["limit_warnings"] = [f"Vượt ngưỡng {WARN_MONTH} giờ/tháng hoặc {WARN_YEAR} giờ/năm", *warn]
    return rows


async def _lock(s: Session, overtime_id: int, status: str, step: str) -> dict:
    if not await s.one("SELECT 1 FROM hr.overtime_requests WHERE id=%s", overtime_id):
        raise Denied(NOT_FOUND)
    if not (await s.one("SELECT hr.can_overtime(%s,%s) AS ok", step, overtime_id))["ok"]:
        raise Denied("Bạn không được thực hiện bước này (thiếu quyền, hoặc yêu cầu có tên bạn).")
    r = await s.one("SELECT * FROM hr.overtime_requests WHERE id=%s FOR UPDATE", overtime_id)
    if r["status"] != status:
        raise DomainError(f"Chưa đúng bước: yêu cầu đang ở trạng thái {r['status']}.")
    return r


async def review(s: Session, overtime_id: int, decision: str, note: str | None) -> dict:
    s.require("overtime.review")
    await _lock(s, overtime_id, "submitted", "review")
    if decision == "reject" and not (note or "").strip():
        raise DomainError("Cần ghi lý do khi từ chối.")
    status = "reviewed" if decision == "endorse" else "rejected"
    must(await s.run("UPDATE hr.overtime_requests SET status=%s, reviewed_by=%s, reviewed_at=now(), review_note=%s WHERE id=%s",
                     status, s.user_id, note, overtime_id))
    return {"overtime_id": overtime_id, "status": status}


async def approve(s: Session, overtime_id: int, decision: str, note: str | None) -> dict:
    s.require("overtime.approve")
    r = await _lock(s, overtime_id, "reviewed", "approve")
    if r["reviewed_by"] == s.user_id:
        raise Denied("Người đã review không được đồng thời là người duyệt.")
    if decision == "reject" and not (note or "").strip():
        raise DomainError("Cần ghi lý do khi từ chối.")
    status = "approved" if decision == "approve" else "rejected"
    must(await s.run("UPDATE hr.overtime_requests SET status=%s, approved_by=%s, approved_at=now(), approval_note=%s WHERE id=%s",
                     status, s.user_id, note, overtime_id))
    return {"overtime_id": overtime_id, "status": status}


async def cancel(s: Session, overtime_id: int) -> dict:
    if not await s.run("""UPDATE hr.overtime_requests SET status='cancelled' WHERE id=%s AND submitted_by=%s
                          AND (status IN ('submitted','reviewed') OR (status='approved' AND start_at > now()))""", overtime_id, s.user_id):
        raise DomainError("Chỉ huỷ được yêu cầu do bạn trình, chưa kết thúc xử lý hoặc chưa tới giờ làm thêm.")
    return {"overtime_id": overtime_id, "status": "cancelled"}


async def my_actions(s: Session) -> list[dict]:
    if not s.permissions & {"overtime.review", "overtime.approve"}:
        return []
    return await s.all(
        """SELECT o.id AS overtime_id, o.work_date, o.reason, CASE o.status WHEN 'submitted' THEN 'Review làm thêm giờ: overtime_review'
             ELSE 'Duyệt làm thêm giờ: overtime_approve' END AS action
           FROM hr.overtime_requests o WHERE (o.status='submitted' AND hr.can_overtime('review', o.id))
              OR (o.status='reviewed' AND hr.can_overtime('approve', o.id)) ORDER BY o.work_date LIMIT 50""")
