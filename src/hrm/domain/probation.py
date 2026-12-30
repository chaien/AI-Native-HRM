"""Chặng 2: thử việc. Quản lý trực tiếp trình -> giám đốc nhân sự review -> tổng giám đốc phê duyệt."""

from datetime import date

from psycopg.types.json import Jsonb

from .changes import must
from .context import Denied, DomainError, Session

OPEN = ("in_progress", "submitted", "reviewed")

# Bước đang chờ và quyền của người phải làm bước đó
FLAGS = """(CASE p.status WHEN 'in_progress' THEN 'quản lý trực tiếp trình đánh giá' WHEN 'submitted' THEN 'giám đốc nhân sự review'
    WHEN 'reviewed' THEN 'tổng giám đốc phê duyệt' END) AS waiting_for,
  (CASE p.status WHEN 'in_progress' THEN hr.can_probation('submit', p.employee_id) WHEN 'submitted' THEN hr.can_probation('review', p.employee_id)
    WHEN 'reviewed' THEN hr.can_probation('approve', p.employee_id) ELSE false END) AS you_can_act"""


async def _find(s: Session, code: str | None, permission: str, lock: bool = False) -> tuple[dict, dict]:
    if code:
        emp = await s.employee(code, permission)
    else:
        s.require(permission)
        emp = await s.one("SELECT * FROM hr.employees WHERE id=%s", s.employee_id)
        if not emp:
            raise DomainError("Tài khoản của bạn không gắn với hồ sơ nhân viên; hãy nêu mã nhân viên.")
    if lock and emp["id"] == s.employee_id:
        raise Denied("Không được xử lý hồ sơ thử việc của chính mình.")
    p = await s.one("SELECT * FROM hr.probations WHERE employee_id=%s ORDER BY id DESC LIMIT 1" + (" FOR UPDATE" if lock else ""), emp["id"])
    if not p:
        raise DomainError(f"{emp['code']} chưa có kỳ thử việc nào.")
    return emp, p


def _expect(p: dict, *status: str) -> None:
    if p["status"] not in status:
        now = {"in_progress": "đang thử việc, chờ quản lý trực tiếp trình", "submitted": "chờ giám đốc nhân sự review",
               "reviewed": "chờ tổng giám đốc phê duyệt", "passed": "đã kết luận đạt", "failed": "đã kết luận không đạt",
               "cancelled": "đã huỷ"}[p["status"]]
        raise DomainError(f"Chưa đúng bước: hồ sơ {now}.")


async def start(s: Session, code: str, start_date: date | None, end_date: date | None) -> dict:
    emp = await s.employee(code, "probation.manage")
    if emp["id"] == s.employee_id:
        raise Denied("Không được xử lý hồ sơ thử việc của chính mình.")
    if emp["termination_date"]:
        raise DomainError("Nhân viên đã có ngày nghỉ việc.")
    if not emp["manager_id"]:
        raise DomainError("Nhân viên chưa có quản lý trực tiếp nên không ai trình đánh giá được; hãy bổ sung quản lý trước.")
    begin = start_date or emp["hire_date"]
    if begin < emp["hire_date"]:
        raise DomainError("Ngày bắt đầu thử việc trước ngày vào làm.")
    limit = (await s.one("SELECT (%s::date + interval '2 months' - interval '1 day')::date AS d", begin))["d"]
    end = end_date or limit
    if not begin <= end <= limit:
        raise DomainError(f"Thử việc tối đa 2 tháng: bắt đầu {begin} thì kết thúc chậm nhất {limit}.")
    if await s.one("SELECT 1 FROM hr.probations WHERE employee_id=%s AND status = ANY(%s)", emp["id"], list(OPEN)):
        raise DomainError("Nhân viên này đang có kỳ thử việc chưa kết thúc.")
    await s.run("INSERT INTO hr.probations(employee_id, start_date, end_date, started_by) VALUES (%s,%s,%s,%s)",
                emp["id"], begin, end, s.user_id)
    return {"employee": emp["code"], "start_date": begin, "end_date": end, "status": "in_progress",
            "next_step": "Quản lý trực tiếp đặt mục tiêu bằng probation_goals_set."}


async def set_goals(s: Session, code: str, goals: list[str]) -> dict:
    emp, p = await _find(s, code, "probation.submit" if "probation.submit" in s.permissions else "probation.manage", lock=True)
    _expect(p, "in_progress")
    must(await s.run("UPDATE hr.probations SET goals=%s WHERE id=%s", goals, p["id"]))
    return {"employee": emp["code"], "goals": goals}


async def get(s: Session, code: str | None) -> dict:
    emp, p = await _find(s, code, "probation.read")
    out = await s.one(
        f"""SELECT hr.employee_label(p.employee_id) AS employee, hr.employee_label(e.manager_id) AS manager, p.start_date, p.end_date,
              p.end_date - current_date AS days_left, p.goals, p.status, p.feedback, p.cancel_reason, {FLAGS}
            FROM hr.probations p JOIN hr.employees e ON e.id=p.employee_id WHERE p.id=%s""", p["id"])
    if emp["id"] == s.employee_id:
        out["note"] = "Nhận xét chỉ hiển thị sau khi tổng giám đốc phê duyệt."
        return out
    out["evaluations_newest_first"] = await s.all(
        """SELECT recommendation, goal_results, internal_comment, employee_feedback, hr.user_label(submitted_by) AS submitted_by, submitted_at,
             review_decision, review_note, hr.user_label(reviewed_by) AS reviewed_by, reviewed_at,
             approval_decision, approval_note, hr.user_label(approved_by) AS approved_by, approved_at
           FROM hr.probation_evaluations WHERE probation_id=%s ORDER BY id DESC""", p["id"])
    return out


async def overview(s: Session, view: str, limit: int) -> list[dict]:
    s.require("probation.read")
    if view == "open":
        return await s.all(
            f"""SELECT hr.employee_label(p.employee_id) AS employee, p.end_date, p.end_date - current_date AS days_left,
                  p.end_date < current_date AS overdue, p.status, {FLAGS}
                FROM hr.probations p WHERE p.status = ANY(%s) ORDER BY p.end_date LIMIT %s""", list(OPEN), limit)
    # Đã kết luận nhưng còn việc phải làm tiếp
    return await s.all(
        """SELECT * FROM (SELECT hr.employee_label(p.employee_id) AS employee, p.end_date, p.status,
             CASE WHEN p.status='passed' AND NOT hr.has_official_contract(p.employee_id) THEN 'Chưa có hợp đồng chính thức: dùng contract_add'
                  WHEN p.status='failed' AND e.termination_date IS NULL THEN 'Chưa làm thủ tục nghỉ việc: dùng employee_termination_propose'
             END AS follow_up
           FROM hr.probations p JOIN hr.employees e ON e.id=p.employee_id WHERE p.status IN ('passed','failed')) x
           WHERE %s = 'concluded' OR follow_up IS NOT NULL ORDER BY end_date DESC LIMIT %s""", view, limit)


async def my_actions(s: Session) -> list[dict]:
    """Bước đang chờ chính người dùng. Việc trình chỉ nhắc khi còn 14 ngày hoặc bị trả lại."""
    if not s.permissions & {"probation.submit", "probation.review", "probation.approve"}:
        return []
    return await s.all(
        """SELECT hr.employee_label(p.employee_id) AS employee, p.end_date, p.end_date < current_date AS overdue,
             CASE p.status WHEN 'in_progress' THEN 'Trình đánh giá thử việc: probation_evaluation_submit'
               WHEN 'submitted' THEN 'Review đánh giá thử việc: probation_evaluation_review'
               ELSE 'Phê duyệt kết quả thử việc: probation_evaluation_approve' END AS action
           FROM hr.probations p
           WHERE (p.status='in_progress' AND hr.can_probation('submit', p.employee_id) AND (p.end_date <= current_date + 14
                    OR EXISTS (SELECT 1 FROM hr.probation_evaluations v WHERE v.probation_id=p.id)))
              OR (p.status='submitted' AND hr.can_probation('review', p.employee_id))
              OR (p.status='reviewed' AND hr.can_probation('approve', p.employee_id))
           ORDER BY p.end_date LIMIT 50""")


async def _move(s: Session, p: dict, status: str, feedback: str | None = None) -> None:
    must(await s.run("UPDATE hr.probations SET status=%s, feedback=%s, closed_at=CASE WHEN %s THEN now() END WHERE id=%s",
                     status, feedback, status in ("passed", "failed"), p["id"]))


async def submit(s: Session, code: str, recommendation: str, internal_comment: str, employee_feedback: str, goal_results: list[dict]) -> dict:
    emp, p = await _find(s, code, "probation.submit", lock=True)
    if emp["manager_id"] != s.employee_id or s.employee_id is None:
        raise Denied("Chỉ quản lý trực tiếp của nhân viên được trình đánh giá thử việc.")
    _expect(p, "in_progress")
    if {g["goal"] for g in goal_results} != set(p["goals"]) or len(goal_results) != len(p["goals"]):
        raise DomainError("goal_results phải đánh giá đủ và đúng nguyên văn từng mục tiêu: " + ("; ".join(p["goals"]) or "(không có mục tiêu)"))
    await s.run("""INSERT INTO hr.probation_evaluations(probation_id, employee_id, recommendation, goal_results, internal_comment,
                     employee_feedback, submitted_by) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                p["id"], emp["id"], recommendation, Jsonb(goal_results), internal_comment, employee_feedback, s.user_id)
    await _move(s, p, "submitted")
    return {"employee": emp["code"], "status": "submitted", "next_step": "Chưa có kết quả. Chờ giám đốc nhân sự review, rồi tổng giám đốc phê duyệt."}


async def _latest(s: Session, p: dict) -> dict:
    return await s.one("SELECT * FROM hr.probation_evaluations WHERE probation_id=%s ORDER BY id DESC LIMIT 1", p["id"])


async def review(s: Session, code: str, decision: str, note: str) -> dict:
    emp, p = await _find(s, code, "probation.review", lock=True)
    _expect(p, "submitted")
    ev = await _latest(s, p)
    must(await s.run("""UPDATE hr.probation_evaluations SET review_decision=%s, review_note=%s, reviewed_by=%s, reviewed_at=now()
                        WHERE id=%s""", decision, note, s.user_id, ev["id"]))
    status = "reviewed" if decision == "endorse" else "in_progress"
    await _move(s, p, status)
    return {"employee": emp["code"], "status": status, "next_step": "Chờ tổng giám đốc phê duyệt." if decision == "endorse"
            else "Đã trả lại để quản lý trực tiếp trình lại."}


async def approve(s: Session, code: str, decision: str, note: str | None) -> dict:
    emp, p = await _find(s, code, "probation.approve", lock=True)
    _expect(p, "reviewed")
    ev = await _latest(s, p)
    if ev["reviewed_by"] == s.user_id:
        raise Denied("Người đã review không được đồng thời là người phê duyệt.")
    if decision == "return" and not (note or "").strip():
        raise DomainError("Cần ghi lý do khi trả lại.")
    must(await s.run("""UPDATE hr.probation_evaluations SET approval_decision=%s, approval_note=%s, approved_by=%s, approved_at=now()
                        WHERE id=%s""", decision, note, s.user_id, ev["id"]))
    if decision == "return":
        await _move(s, p, "in_progress")
        return {"employee": emp["code"], "status": "in_progress", "next_step": "Đã trả lại để quản lý trực tiếp trình lại từ đầu."}
    passed = ev["recommendation"] == "pass"
    await _move(s, p, "passed" if passed else "failed", ev["employee_feedback"])
    return {"employee": emp["code"], "status": "passed" if passed else "failed",
            "next_step": "Nhân sự ghi nhận hợp đồng chính thức bằng contract_add." if passed
            else "Nhân viên CHƯA nghỉ việc trên hệ thống: nhân sự cần tạo employee_termination_propose."}


async def cancel(s: Session, code: str, reason: str) -> dict:
    emp, p = await _find(s, code, "probation.manage", lock=True)
    _expect(p, *OPEN)
    must(await s.run("UPDATE hr.probations SET status='cancelled', cancel_reason=%s, closed_at=now() WHERE id=%s", reason, p["id"]))
    return {"employee": emp["code"], "status": "cancelled"}
