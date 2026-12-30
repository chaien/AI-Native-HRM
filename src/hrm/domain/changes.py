"""Yêu cầu thay đổi: đề nghị -> [review] -> người khác duyệt -> hệ thống áp dụng.

Loại có review_permission (lương, thang lương, điều chuyển, bổ nhiệm) đi ba bước; các loại còn lại hai bước.

Database chặn độc lập việc tự duyệt và chặn ghi trực tiếp vào bảng nhạy cảm, vì
các bảng đó chỉ nhận thay đổi khi phiên hiện tại có quyền *duyệt*.
"""

from collections.abc import Awaitable, Callable
from uuid import UUID

from psycopg.types.json import Jsonb

from .context import NOT_FOUND, Denied, DomainError, Session

APPLY: dict[str, Callable[[Session, dict], Awaitable[dict | None]]] = {}


def applier(kind: str):
    def reg(fn):
        APPLY[kind] = fn
        return fn
    return reg


def must(rowcount: int) -> None:
    """RLS lọc UPDATE/DELETE ngoài phạm vi thành 0 dòng; không được coi đó là thành công."""
    if not rowcount:
        raise Denied("Không áp dụng được: đối tượng không tồn tại hoặc ngoài phạm vi quyền của bạn.")


async def propose(s: Session, kind: str, summary: str, payload: dict, reason: str,
                  employee_id: UUID | None = None, user_id: UUID | None = None) -> dict:
    k = await s.one("SELECT * FROM hr.change_kinds WHERE kind = %s", kind)
    s.require(k["propose_permission"])
    if not (await s.one("SELECT hr.can_propose(%s, %s) AS ok", kind, employee_id))["ok"]:
        raise Denied(NOT_FOUND)
    if not reason.strip():
        raise DomainError("Cần nêu lý do.")
    row = await s.one(
        """INSERT INTO hr.change_requests(kind, target_employee_id, target_user_id, summary, payload, reason, requested_by)
           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        kind, employee_id, user_id, summary, Jsonb(payload), reason, s.user_id)
    three = (await s.one("SELECT hr.needs_review(%s, %s) AS x", kind, employee_id))["x"]
    return {"request_id": row["id"], "status": "pending", "summary": summary, "next_step": "CHƯA có hiệu lực. " + (
        "Chờ giám đốc nhân sự review, rồi tổng giám đốc duyệt." if three else f"Cần một người khác có quyền '{k['approve_permission']}' duyệt.")}


SELECT = """SELECT c.id AS request_id, c.kind, k.name AS kind_name, c.summary, c.reason, c.status,
  hr.employee_label(c.target_employee_id) AS employee, hr.user_label(c.requested_by) AS requested_by, c.requested_at,
  hr.user_label(c.reviewed_by) AS reviewed_by, c.review_note, hr.user_label(c.decided_by) AS decided_by, c.decided_at, c.decision_note,
  CASE WHEN c.status = 'pending' THEN CASE WHEN c.reviewed_by IS NULL AND hr.needs_review(c.kind, c.target_employee_id) THEN 'review' ELSE 'duyệt' END END AS waiting_for,
  (c.status = 'pending' AND c.reviewed_by IS NULL AND (c.target_employee_id IS NULL OR c.target_employee_id IS DISTINCT FROM hr.my_employee_id())
   AND hr.can_review(c.kind, c.target_employee_id)) AS you_can_review,
  (c.status = 'pending' AND c.target_user_id IS DISTINCT FROM hr.me() AND c.reviewed_by IS DISTINCT FROM hr.me()
   AND (c.requested_by <> hr.me() OR c.reviewed_by <> c.requested_by)
   AND (c.reviewed_by IS NOT NULL OR NOT hr.needs_review(c.kind, c.target_employee_id))
   AND (c.target_employee_id IS NULL OR c.target_employee_id IS DISTINCT FROM hr.my_employee_id())
   AND hr.can_decide(c.kind, c.target_employee_id)) AS you_can_decide"""


async def list_requests(s: Session, status: str | None, limit: int) -> list[dict]:
    return await s.all(
        SELECT + """ FROM hr.change_requests c JOIN hr.change_kinds k USING (kind)
        WHERE (%s::text IS NULL OR c.status = %s) ORDER BY c.id DESC LIMIT %s""", status, status, limit)


async def get(s: Session, request_id: int) -> dict:
    row = await s.one(SELECT + ", c.payload AS proposed, c.target_employee_id FROM hr.change_requests c "
                      "JOIN hr.change_kinds k USING (kind) WHERE c.id = %s", request_id)
    if not row:
        raise Denied(NOT_FOUND)
    if on := row["proposed"].get("redacted_on"):
        del row["target_employee_id"]
        return row | {"proposed": None, "note": f"Giá trị trong yêu cầu này đã được xoá ngày {on} theo thời hạn lưu dữ liệu cá nhân."}
    if row["kind"] in ("employee_import", "salary_import"):  # danh sách dài: chỉ trả phần tổng hợp
        p = row["proposed"]
        del row["target_employee_id"]
        return row | {"proposed": {"row_count": len(p["rows"]), "totals": p["totals"], "warnings": p["warnings"]},
                      "note": "Xem từng dòng bằng import_rows với request_id này trước khi quyết định."}
    row["current"] = await _current(s, row["kind"], row.pop("target_employee_id"), row["proposed"])
    return row


async def _current(s: Session, kind: str, emp: UUID | None, payload: dict) -> dict | None:
    """Giá trị hiện tại để người duyệt so sánh; vẫn chịu RLS của người đang xem."""
    if kind == "attendance_correction":
        return await s.one("SELECT day, status, check_in, check_out, work_credit FROM hr.attendance_days(%s, %s, %s)",
                           [emp], payload["work_date"], payload["work_date"])
    if kind == "payroll_policy":
        return await s.one("SELECT * FROM hr.payroll_policies WHERE effective_from < %s ORDER BY effective_from DESC LIMIT 1", payload["effective_from"])
    if kind == "compensation_change":
        from .appraisal import recent  # tránh import vòng
        now = await s.one("""SELECT base_salary, allowance, position_allowance, grade, step, currency, effective_from FROM hr.compensation
                             WHERE employee_id = %s ORDER BY effective_from DESC LIMIT 1""", emp)
        return (now or {}) | {"recent_appraisals": await recent(s, emp)}
    if kind == "pay_grade":
        return await s.one("SELECT grade, name, salaries, effective_from FROM hr.pay_grades WHERE grade=%s AND effective_from<%s ORDER BY effective_from DESC LIMIT 1",
                           payload["grade"], payload["effective_from"])
    if kind.startswith("dependent_"):
        return {"dependents": await s.all("SELECT id, full_name, relationship, from_month, to_month FROM hr.tax_dependents WHERE employee_id=%s", emp)}
    q = {
        "identity_update": """SELECT national_id, tax_code, social_insurance_no, bank_name, bank_account
                              FROM hr.employee_identity WHERE employee_id = %s""",
        "position": """SELECT u.code AS unit, e.job_title, hr.employee_label(e.manager_id) AS manager, e.hire_date, e.termination_date,
                         (SELECT count(*) FROM hr.employees r WHERE r.manager_id=e.id AND (r.termination_date IS NULL OR r.termination_date>=current_date)) AS direct_reports
                       FROM hr.employees e JOIN hr.org_units u ON u.id = e.org_unit_id WHERE e.id = %s""",
    }.get("position" if kind in ("transfer", "appointment", "appointment_result", "resignation", "termination") else kind)
    return await s.one(q, emp) if q else None


async def decide(s: Session, request_id: int, approve: bool, note: str | None) -> dict:
    req = await s.one("SELECT * FROM hr.change_requests WHERE id = %s", request_id)
    if not req:
        raise Denied(NOT_FOUND)
    # Khoá để hai người duyệt cùng lúc không áp dụng hai lần
    req = await s.one("SELECT * FROM hr.change_requests WHERE id = %s AND status = 'pending' FOR UPDATE", request_id)
    if not req:
        raise DomainError("Yêu cầu đã được xử lý.")
    if req["requested_by"] == s.user_id and not (approve and req["reviewed_by"] not in (None, s.user_id)):
        raise Denied("Không được tự duyệt yêu cầu do chính bạn tạo." if approve else "Yêu cầu do bạn tạo: hãy rút lại bằng change_request_cancel.")
    if (s.employee_id and req["target_employee_id"] == s.employee_id) or req["target_user_id"] == s.user_id:
        raise Denied("Không được duyệt yêu cầu về chính bạn.")
    if not (await s.one("SELECT hr.can_decide(%s, %s) AS ok", req["kind"], req["target_employee_id"]))["ok"]:
        raise Denied("Bạn không có quyền duyệt yêu cầu này." + (" Ở bước của bạn, dùng change_request_review." if req["reviewed_by"] is None else ""))
    if approve and req["reviewed_by"] == s.user_id:
        raise Denied("Người đã review không được đồng thời là người duyệt.")
    if not approve and not (note or "").strip():
        raise DomainError("Cần ghi lý do khi từ chối.")
    status = "approved" if approve else "rejected"
    must(await s.run(
        "UPDATE hr.change_requests SET status=%s, decided_by=%s, decided_at=now(), decision_note=%s WHERE id=%s",
        status, s.user_id, note, request_id))
    extra = await APPLY[req["kind"]](s, req) if approve else None
    return {"request_id": request_id, "status": status, "summary": req["summary"]} | (extra or {})


async def review(s: Session, request_id: int, endorse: bool, note: str | None) -> dict:
    if not await s.one("SELECT 1 FROM hr.change_requests WHERE id=%s", request_id):
        raise Denied(NOT_FOUND)
    req = await s.one("SELECT * FROM hr.change_requests WHERE id=%s AND status='pending' FOR UPDATE", request_id)
    if not req:
        raise DomainError("Yêu cầu đã được xử lý.")
    if (await s.one("SELECT hr.can_review(%s,%s) AS ok", req["kind"], req["target_employee_id"]))["ok"] is not True:
        raise Denied("Bạn không có quyền review yêu cầu này, hoặc loại yêu cầu này không có bước review.")
    if s.employee_id and req["target_employee_id"] == s.employee_id:
        raise Denied("Không được review yêu cầu về chính bạn.")
    if req["reviewed_by"]:
        raise DomainError("Yêu cầu đã được review, đang chờ duyệt.")
    if endorse:
        must(await s.run("UPDATE hr.change_requests SET reviewed_by=%s, reviewed_at=now(), review_note=%s WHERE id=%s", s.user_id, note, request_id))
        return {"request_id": request_id, "status": "pending", "summary": req["summary"], "next_step": "Đã review. Chờ tổng giám đốc duyệt."}
    if req["requested_by"] == s.user_id:
        raise Denied("Yêu cầu do bạn tạo: hãy rút lại bằng change_request_cancel.")
    if not (note or "").strip():
        raise DomainError("Cần ghi lý do khi từ chối.")
    must(await s.run("UPDATE hr.change_requests SET status='rejected', decided_by=%s, decided_at=now(), decision_note=%s WHERE id=%s", s.user_id, note, request_id))
    return {"request_id": request_id, "status": "rejected", "summary": req["summary"]}


async def cancel(s: Session, request_id: int) -> dict:
    if not await s.run("UPDATE hr.change_requests SET status='cancelled' WHERE id=%s AND requested_by=%s AND status='pending'",
                       request_id, s.user_id):
        raise DomainError("Chỉ huỷ được yêu cầu do bạn tạo và còn đang chờ duyệt.")
    return {"request_id": request_id, "status": "cancelled"}
