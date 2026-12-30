"""Chặng 6: điều chuyển, bổ nhiệm (6 tháng thử thách) và thang bậc lương.

Việc đổi vị trí do các hàm hr.move_* trong database thực hiện từ nội dung đã duyệt.
"""

from datetime import date, timedelta
from decimal import Decimal

from . import changes
from .context import NOT_FOUND, Denied, DomainError, Session

CONFIRM_WINDOW = 30  # được trình "đạt" từ 30 ngày trước khi hết thử thách


async def _subject(s: Session, code: str) -> dict:
    emp = await s.employee(code, "employee.transfer.propose")
    if s.employee_id is None or emp["manager_id"] != s.employee_id:
        raise Denied(f"{emp['code']}: chỉ quản lý trực tiếp được trình.")
    if emp["termination_date"] and emp["termination_date"] < s.today:
        raise DomainError("Nhân viên đã nghỉ việc.")
    return emp


async def _find(s: Session, code: str) -> dict:
    row = await s.one("SELECT * FROM hr.move_find_employee(%s)", code.strip().upper())
    if not row:
        raise DomainError(f"Không có nhân viên đang làm việc mã {code}.")
    return row


async def _payload(s: Session, emp: dict, kind: str, unit: str | None, manager: str | None, title: str | None, effective: date | None) -> dict:
    effective = effective or s.today
    if effective < s.today:
        raise DomainError("Ngày hiệu lực không được trước hôm nay.")
    p: dict = {}
    if unit:
        u = await s.unit(unit)
        if u["id"] != emp["org_unit_id"]:
            p["unit"] = u["code"]
    if manager:
        m = await _find(s, manager)
        if m["id"] == emp["id"]:
            raise DomainError("Nhân viên không thể là quản lý của chính mình.")
        if m["id"] != emp["manager_id"]:
            p["manager"] = m["code"]
    if title and title != emp["job_title"]:
        p["job_title"] = title
    if not p:
        raise DomainError("Không có gì thay đổi: cần đơn vị, quản lý hoặc chức danh khác hiện tại.")
    msg = (await s.one("SELECT hr.move_conflict(%s,%s,%s) AS m", emp["id"], kind, set(p) == {"manager"}))["m"]
    if msg:
        raise DomainError(msg)
    return p | {"effective_from": effective.isoformat()}


def _text(p: dict) -> str:
    names = {"job_title": "chức danh", "unit": "đơn vị", "manager": "quản lý"}
    d = date.fromisoformat(p["effective_from"])
    return ", ".join(f"{v} {p[k]}" for k, v in names.items() if k in p) + f", từ {d:%d/%m/%Y}"


async def propose_transfer(s: Session, code: str, unit: str | None, manager: str | None, title: str | None, effective: date | None, reason: str) -> dict:
    emp = await _subject(s, code)
    p = await _payload(s, emp, "transfer", unit, manager, title, effective)
    r = await changes.propose(s, "transfer", f"Điều chuyển {emp['code']}: {_text(p)}", p, reason, emp["id"])
    if "unit" in p and "manager" not in p:
        r["note"] = "Chưa nêu quản lý mới: nhân viên vẫn báo cáo cho quản lý hiện tại."
    return r


async def propose_appointment(s: Session, code: str, title: str, unit: str | None, manager: str | None, team: list[str],
                              effective: date | None, reason: str) -> dict:
    emp = await _subject(s, code)
    p = await _payload(s, emp, "appointment", unit, manager, title, effective)
    if "job_title" not in p:
        raise DomainError("Bổ nhiệm phải có chức danh mới; nếu chỉ đổi đơn vị hoặc quản lý thì dùng employee_transfer_propose.")
    members = [await _find(s, c) for c in dict.fromkeys(c.strip().upper() for c in team)]
    if emp["id"] in [m["id"] for m in members]:
        raise DomainError("Người được bổ nhiệm không thể nằm trong đội của chính mình.")
    p["team"] = [m["code"] for m in members]
    r = await changes.propose(s, "appointment", f"Bổ nhiệm {emp['code']}: {_text(p)}, thử thách 6 tháng"
                              + (f", quản lý {len(members)} người" if members else ""), p, reason, emp["id"])
    return r | {"team": [m["label"] for m in members]}


@changes.applier("transfer")
@changes.applier("appointment")
async def _apply_move(s: Session, req: dict) -> dict:
    m = await s.one("SELECT * FROM hr.move_record(%s)", req["id"])
    out = {"move_id": m["move_id"], "move_status": m["move_status"], "effective_from": m["move_from"]}
    if m["move_status"] == "scheduled":
        out["note"] = "Tự có hiệu lực vào ngày effective_from."
    if req["kind"] == "appointment":
        out["next_steps"] = ["Quản trị quyền gán vai trò MANAGER nếu người này cần quyền quản lý trong hệ thống (role_assign_propose).",
                             "Chuyên viên lương đề nghị lương, phụ cấp chức vụ nếu có (compensation_change_propose)."]
    return out


async def propose_result(s: Session, code: str, result: str, feedback: str, reason: str) -> dict:
    emp = await _subject(s, code)
    m = await s.one("SELECT * FROM hr.personnel_moves WHERE employee_id=%s AND status='trial'", emp["id"])
    if not m:
        raise DomainError("Nhân viên không trong thời gian thử thách bổ nhiệm.")
    opens = m["trial_end"] - timedelta(days=CONFIRM_WINDOW)
    if result == "confirm" and s.today < opens:
        raise DomainError(f"Thử thách tới {m['trial_end']:%d/%m/%Y}; trình kết quả đạt từ ngày {opens:%d/%m/%Y}.")
    if await s.one("SELECT 1 FROM hr.change_requests WHERE kind='appointment_result' AND status='pending' AND target_employee_id=%s", emp["id"]):
        raise DomainError("Đã có kết quả thử thách đang chờ xử lý.")
    return await changes.propose(
        s, "appointment_result", f"Thử thách bổ nhiệm {emp['code']}: {'ĐẠT, giữ vị trí' if result == 'confirm' else 'KHÔNG ĐẠT, về vị trí cũ'}",
        {"move_id": m["id"], "result": result, "feedback": feedback}, reason, emp["id"])


@changes.applier("appointment_result")
async def _apply_result(s: Session, req: dict) -> dict:
    await s.run("SELECT hr.move_finish_trial(%s)", req["id"])
    if req["payload"]["result"] == "confirm":
        return {"move_status": "confirmed"}
    left = await s.all("SELECT code FROM hr.employees WHERE manager_id=%s AND (termination_date IS NULL OR termination_date>=current_date) ORDER BY 1",
                       req["target_employee_id"])
    return {"move_status": "reverted", "still_reporting_to_them": [r["code"] for r in left],
            "next_steps": ["Quản trị quyền thu hồi vai trò MANAGER nếu đã cấp cho lần bổ nhiệm này.",
                           "Chuyên viên lương điều chỉnh lương, phụ cấp chức vụ nếu đã tăng."]}


async def cancel(s: Session, move_id: int, note: str) -> dict:
    s.require("employee.transfer.approve")
    if not await s.one("SELECT 1 FROM hr.personnel_moves WHERE id=%s", move_id):
        raise Denied(NOT_FOUND)
    await s.run("SELECT hr.move_cancel(%s,%s)", move_id, note)
    return {"move_id": move_id, "status": "cancelled"}


async def list_moves(s: Session, code: str | None, status: str | None, limit: int, offset: int) -> dict:
    s.require("employee.move.read")
    emp = (await s.employee(code, "employee.move.read"))["id"] if code else None
    rows = await s.all(
        """SELECT m.id AS move_id, m.kind, hr.employee_label(m.employee_id) AS employee, m.job_title, u.code AS unit, hr.employee_label(m.manager_id) AS manager,
             cardinality(m.team) AS team_size, m.effective_from, m.status, m.trial_end, m.close_note, m.apply_error,
             m.previous->>'job_title' AS previous_job_title, (SELECT code FROM hr.org_units WHERE id=(m.previous->>'unit')::uuid) AS previous_unit
           FROM hr.personnel_moves m LEFT JOIN hr.org_units u ON u.id=m.org_unit_id
           WHERE (%s::uuid IS NULL OR m.employee_id=%s) AND (%s::text IS NULL OR m.status=%s) ORDER BY m.effective_from DESC, m.id DESC LIMIT %s OFFSET %s""",
        emp, emp, status, status, limit, offset)
    return {"moves": rows, "note": "unit, manager, job_title trống nghĩa là giữ nguyên."}


async def my_actions(s: Session) -> list[dict]:
    out: list[dict] = []
    p = s.permissions
    if p & {"compensation.review", "compensation.approve", "employee.transfer.review", "employee.transfer.approve", "payscale.review", "payscale.approve",
            "employee.terminate.review", "employee.terminate.approve"}:
        rows = await s.all(f"""SELECT * FROM ({changes.SELECT} FROM hr.change_requests c JOIN hr.change_kinds k USING (kind)
                               WHERE c.status='pending' AND k.review_permission IS NOT NULL) x WHERE you_can_review OR you_can_decide ORDER BY request_id LIMIT 50""")
        out += [{"request_id": r["request_id"], "summary": r["summary"],
                 "action": "Review: change_request_review" if r["you_can_review"] else "Duyệt: change_request_decide"} for r in rows]
    if "employee.transfer.propose" in p and s.employee_id:
        out += await s.all(
            """SELECT m.id AS move_id, hr.employee_label(m.employee_id) AS employee, m.job_title, m.trial_end AS due, m.trial_end < current_date AS overdue,
                 'Trình kết quả thử thách: appointment_result_propose' AS action
               FROM hr.personnel_moves m JOIN hr.employees e ON e.id=m.employee_id
               WHERE m.status='trial' AND e.manager_id=%s AND m.trial_end <= current_date + %s::int AND NOT EXISTS (
                 SELECT 1 FROM hr.change_requests c WHERE c.kind='appointment_result' AND c.status='pending' AND c.target_employee_id=m.employee_id)
               ORDER BY m.trial_end""", s.employee_id, CONFIRM_WINDOW)
    if p & {"employee.transfer.review", "employee.transfer.approve"}:
        out += await s.all("""SELECT id AS move_id, hr.employee_label(employee_id) AS employee, apply_error AS error,
                                'Quyết định không áp dụng được khi tới ngày; cần trình lại' AS action
                              FROM hr.personnel_moves WHERE status='error' AND effective_from > current_date - 30 ORDER BY id""")
    if "compensation.propose" in p:
        out += await s.all(
            """SELECT m.id AS move_id, hr.employee_label(m.employee_id) AS employee, m.job_title, m.status,
                 'Xem xét lương, phụ cấp chức vụ: compensation_change_propose' AS action
               FROM hr.personnel_moves m WHERE m.kind='appointment' AND m.status IN ('trial','reverted') AND m.employee_id IS DISTINCT FROM hr.my_employee_id()
                 AND coalesce(m.closed_at, m.applied_at) > now() - interval '45 days'
                 AND NOT EXISTS (SELECT 1 FROM hr.compensation c WHERE c.employee_id=m.employee_id AND c.created_at >= coalesce(m.closed_at, m.applied_at))
                 AND NOT EXISTS (SELECT 1 FROM hr.change_requests c WHERE c.kind='compensation_change' AND c.status='pending' AND c.target_employee_id=m.employee_id)
               ORDER BY m.id LIMIT 50""")
    return out


# ----- Thang bậc lương -----
async def grade_salary(s: Session, grade: str, step: int, on: date) -> tuple[str, Decimal]:
    g = await s.one("SELECT * FROM hr.pay_grades WHERE grade=%s AND effective_from<=%s ORDER BY effective_from DESC LIMIT 1", grade.strip().upper(), on)
    if not g or not g["salaries"]:
        raise DomainError(f"Ngạch {grade} không có hiệu lực vào ngày {on:%d/%m/%Y}. Xem pay_grade_list.")
    if step > len(g["salaries"]):
        raise DomainError(f"Ngạch {g['grade']} chỉ có {len(g['salaries'])} bậc.")
    return g["grade"], g["salaries"][step - 1]


async def list_grades(s: Session) -> dict:
    s.require("payscale.read")
    rows = await s.all("""SELECT grade, name, salaries, effective_from, effective_from > current_date AS upcoming FROM hr.pay_grades g
                          WHERE effective_from >= coalesce((SELECT max(effective_from) FROM hr.pay_grades x WHERE x.grade=g.grade AND x.effective_from<=current_date), '-infinity')
                          ORDER BY grade, effective_from""")
    return {"grades": [{"grade": r["grade"], "name": r["name"], "effective_from": r["effective_from"], "upcoming": r["upcoming"], "retired": not r["salaries"],
                        "steps": [{"step": i, "base_salary": v} for i, v in enumerate(r["salaries"], 1)]} for r in rows]}


async def propose_grade(s: Session, grade: str, name: str, salaries: list[Decimal], effective: date, reason: str) -> dict:
    s.require("payscale.propose")
    grade = grade.strip().upper()
    if any(b <= a for a, b in zip(salaries, salaries[1:])):
        raise DomainError("Lương phải tăng dần theo bậc.")
    if await s.one("SELECT 1 FROM hr.pay_grades WHERE grade=%s AND effective_from>=%s", grade, effective):
        raise DomainError("Ngạch này đã có mức áp dụng từ ngày đó hoặc sau đó; hãy chọn ngày hiệu lực muộn hơn.")
    r = await changes.propose(s, "pay_grade", f"{'Thang lương' if salaries else 'Ngừng dùng'} ngạch {grade}"
                              + (f": {len(salaries)} bậc" if salaries else "") + f", từ {effective:%d/%m/%Y}",
                              {"grade": grade, "name": name, "salaries": [str(x) for x in salaries], "effective_from": effective.isoformat()}, reason)
    return r | {"note": "Lương của người đang hưởng ngạch này KHÔNG tự thay đổi; cần đề nghị lại cho từng người."}


@changes.applier("pay_grade")
async def _apply_grade(s: Session, req: dict) -> None:
    p = req["payload"]
    await s.run("INSERT INTO hr.pay_grades(grade, effective_from, name, salaries, change_request_id) VALUES (%s,%s,%s,%s::numeric[],%s)",
                p["grade"], p["effective_from"], p["name"], p["salaries"], req["id"])
