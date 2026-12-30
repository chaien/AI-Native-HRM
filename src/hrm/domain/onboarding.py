"""Chặng 1: tiếp nhận nhân viên (onboarding) bằng checklist nhiều bên cùng làm."""

from datetime import date, timedelta
from uuid import uuid4

from .changes import must
from .context import NOT_FOUND, Denied, DomainError, Session

PHASE = "onboarding"

TASK = """SELECT t.id AS task_id, hr.employee_label(t.employee_id) AS employee, t.title, t.description, t.assignee,
  u.code AS assignee_unit, t.due_date, t.required, t.status, (t.status='pending' AND t.due_date < current_date) AS overdue,
  hr.user_label(t.done_by) AS done_by, t.done_at, t.note
  FROM hr.checklist_tasks t LEFT JOIN hr.org_units u ON u.id = t.assignee_unit_id """


# ----- Mẫu -----
async def templates(s: Session) -> list[dict]:
    rows = await s.all("SELECT code, name FROM hr.checklist_templates WHERE phase=%s ORDER BY code", PHASE)
    for r in rows:
        r["tasks"] = await s.all(
            """SELECT t.title, t.description, t.assignee, u.code AS unit_code, t.due_offset_days, t.required
               FROM hr.checklist_template_tasks t LEFT JOIN hr.org_units u ON u.id=t.assignee_unit_id
               WHERE template_code=%s ORDER BY position""", r["code"])
    return rows


async def _assignee_unit(s: Session, assignee: str, unit_code: str | None):
    if (assignee == "unit") != bool(unit_code):
        raise DomainError("unit_code bắt buộc khi assignee = unit và phải bỏ trống trong các trường hợp khác.")
    return (await s.unit(unit_code))["id"] if unit_code else None


async def save_template(s: Session, code: str, name: str, tasks: list[dict]) -> dict:
    s.require("onboarding.template")
    code = code.strip().upper()
    await s.run("""INSERT INTO hr.checklist_templates VALUES (%s,%s,%s)
                   ON CONFLICT (code) DO UPDATE SET name=excluded.name""", code, PHASE, name)
    await s.run("DELETE FROM hr.checklist_template_tasks WHERE template_code=%s", code)
    for i, t in enumerate(tasks, 1):
        await s.run("INSERT INTO hr.checklist_template_tasks VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", code, i, t["title"], t["description"],
                    t["assignee"], await _assignee_unit(s, t["assignee"], t["unit_code"]), t["due_offset_days"], t["required"])
    return {"template_code": code, "tasks": len(tasks), "note": "Chỉ áp dụng cho lần tiếp nhận bắt đầu từ bây giờ."}


# ----- Vòng đời -----
async def start(s: Session, code: str, template_code: str) -> dict:
    emp = await s.employee(code, "onboarding.manage")
    if emp["id"] == s.employee_id:
        raise Denied("Không được tự quản lý việc tiếp nhận của chính mình.")
    if emp["termination_date"]:
        raise DomainError("Nhân viên đã có ngày nghỉ việc.")
    if await s.one("SELECT 1 FROM hr.checklists WHERE employee_id=%s AND phase=%s AND status='in_progress'", emp["id"], PHASE):
        raise DomainError("Nhân viên này đang trong quá trình tiếp nhận.")
    tasks = await s.all("SELECT * FROM hr.checklist_template_tasks WHERE template_code=%s ORDER BY position", template_code.strip().upper())
    if not tasks:
        raise DomainError(f"Không có mẫu '{template_code}'. Xem onboarding_template_list.")
    cid = uuid4()
    await s.run("INSERT INTO hr.checklists(id, employee_id, phase, template_code, anchor_date, started_by) VALUES (%s,%s,%s,%s,%s,%s)",
                cid, emp["id"], PHASE, tasks[0]["template_code"], emp["hire_date"], s.user_id)
    for t in tasks:
        await _insert_task(s, cid, emp["id"], t["title"], t["description"], t["assignee"], t["assignee_unit_id"],
                           emp["hire_date"] + timedelta(days=t["due_offset_days"]), t["required"])
    return await get(s, code)


async def _insert_task(s: Session, cid, eid, title, desc, assignee, unit, due, required) -> None:
    await s.run("""INSERT INTO hr.checklist_tasks(checklist_id, employee_id, phase, title, description, assignee, assignee_unit_id, due_date, required)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""", cid, eid, PHASE, title, desc, assignee, unit, due, required)


async def _latest(s: Session, code: str | None, permission: str) -> tuple[dict, dict]:
    if code:
        emp = await s.employee(code, permission)
    else:
        s.require(permission)
        emp = await s.one("SELECT * FROM hr.employees WHERE id=%s", s.employee_id)
        if not emp:
            raise DomainError("Tài khoản của bạn không gắn với hồ sơ nhân viên; hãy nêu mã nhân viên.")
    c = await s.one("SELECT * FROM hr.checklists WHERE employee_id=%s AND phase=%s ORDER BY started_at DESC LIMIT 1", emp["id"], PHASE)
    if not c:
        raise DomainError(f"{emp['code']} chưa có quá trình tiếp nhận nào.")
    return emp, c


async def get(s: Session, code: str | None) -> dict:
    emp, c = await _latest(s, code, "onboarding.read")
    ready = await s.one("SELECT * FROM hr.onboarding_readiness(%s)", emp["id"])
    return {"employee": f"{emp['code']} - {emp['full_name']}", "hire_date": emp["hire_date"], "status": c["status"],
            "template_code": c["template_code"], "close_note": c["close_note"],
            "tasks": await s.all(TASK + "WHERE t.checklist_id=%s ORDER BY t.due_date, t.id", c["id"]),
            "record_readiness": ready}


async def overview(s: Session, status: str, limit: int) -> list[dict]:
    s.require("onboarding.read")
    return await s.all(
        """SELECT hr.employee_label(c.employee_id) AS employee, c.anchor_date AS hire_date, c.status, p.done, p.total, p.overdue
           FROM (SELECT * FROM hr.checklists WHERE phase=%s AND status=%s ORDER BY anchor_date DESC LIMIT %s) c
           CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE t.status<>'pending') AS done, count(*) AS total,
               count(*) FILTER (WHERE t.status='pending' AND t.due_date < current_date) AS overdue
             FROM hr.checklist_tasks t WHERE t.checklist_id=c.id) p
           ORDER BY p.overdue DESC, c.anchor_date""", PHASE, status, limit)


async def close(s: Session, code: str, result: str, note: str | None) -> dict:
    emp, c = await _latest(s, code, "onboarding.manage")
    if c["status"] != "in_progress":
        raise DomainError("Quá trình tiếp nhận đã kết thúc.")
    if result == "cancelled" and not (note or "").strip():
        raise DomainError("Cần ghi lý do khi huỷ.")
    if result == "completed":
        left = await s.all("SELECT title FROM hr.checklist_tasks WHERE checklist_id=%s AND required AND status='pending'", c["id"])
        if left:
            raise DomainError("Còn việc bắt buộc chưa xong: " + "; ".join(r["title"] for r in left))
    must(await s.run("UPDATE hr.checklists SET status=%s, closed_by=%s, closed_at=now(), close_note=%s WHERE id=%s",
                     result, s.user_id, note, c["id"]))
    out = {"employee": emp["code"], "status": result}
    if result == "completed":
        ready = await s.one("SELECT * FROM hr.onboarding_readiness(%s)", emp["id"])
        out["record_still_missing"] = [k for k, v in (ready or {}).items() if not v]
    else:
        out["next_step"] = "Hồ sơ nhân viên vẫn còn hiệu lực. Nếu người này không nhận việc, dùng employee_termination_propose."
    return out


# ----- Công việc -----
async def add_task(s: Session, code: str, title: str, description: str | None, assignee: str, unit_code: str | None,
                   due: date, required: bool) -> dict:
    emp, c = await _latest(s, code, "onboarding.manage")
    if c["status"] != "in_progress":
        raise DomainError("Quá trình tiếp nhận đã kết thúc.")
    await _insert_task(s, c["id"], emp["id"], title, description, assignee, await _assignee_unit(s, assignee, unit_code), due, required)
    return {"employee": emp["code"], "title": title, "due_date": due, "result": "added"}


async def my_tasks(s: Session, limit: int) -> list[dict]:
    return await s.all(
        TASK + """WHERE t.id IN (SELECT hr.my_task_ids(true))
          OR (t.assignee='hr' AND t.status='pending' AND t.phase='onboarding'
              AND t.employee_id IS DISTINCT FROM (SELECT hr.my_employee_id())
              AND t.employee_id IN (SELECT hr.visible_employees('onboarding.manage'))
              AND t.checklist_id IN (SELECT id FROM hr.checklists WHERE status='in_progress'))
          ORDER BY t.due_date, t.id LIMIT %s""", limit)


async def _set_task(s: Session, task_id: int, status: str, note: str | None, expect: str) -> dict:
    row = await s.one("SELECT title, status, employee_id FROM hr.checklist_tasks WHERE id=%s", task_id)
    if not row:
        raise Denied(NOT_FOUND)
    if (row["status"] == "pending") != (expect == "pending"):
        raise DomainError(f"Công việc đang ở trạng thái {row['status']}.")
    pending = status == "pending"
    if not await s.run("""UPDATE hr.checklist_tasks SET status=%s, note=%s, done_by=%s, done_at=CASE WHEN %s THEN NULL ELSE now() END
                          WHERE id=%s""", status, note, None if pending else s.user_id, pending, task_id):
        raise Denied("Việc này không giao cho bạn, hoặc quá trình tiếp nhận đã kết thúc.")
    return {"task_id": task_id, "title": row["title"], "status": status}


async def complete_task(s: Session, task_id: int, note: str | None) -> dict:
    return await _set_task(s, task_id, "done", note, "pending")


async def adjust_task(s: Session, task_id: int, action: str, note: str) -> dict:
    s.require("onboarding.manage")
    return await _set_task(s, task_id, "skipped" if action == "skip" else "pending", note, "pending" if action == "skip" else "closed")
