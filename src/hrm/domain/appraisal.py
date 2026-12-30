"""Chặng 5: đánh giá định kỳ nửa năm. Quy trình và kiểm quyền nằm trong các hàm hr.appraisal_* của database."""

from datetime import date, timedelta

from .context import NOT_FOUND, Denied, DomainError, Session

RECOMMEND = {"none": None, "raise": "tăng lương", "grade": "tăng bậc", "raise_and_grade": "tăng lương và tăng bậc"}


async def _cycle(s: Session, code: str | None) -> dict:
    c = await s.one("""SELECT code, from_date, to_date, self_due, manager_due, status, hr.user_label(reviewed_by) AS reviewed_by, review_note,
                         hr.user_label(approved_by) AS approved_by, approval_note
                       FROM hr.appraisal_cycles WHERE %s::text IS NULL OR code=%s ORDER BY code DESC LIMIT 1""", code, code)
    if not c:
        raise DomainError(f"Không có kỳ đánh giá {code}." if code else "Chưa mở kỳ đánh giá nào.")
    return c


async def open_cycle(s: Session, code: str, self_due: date | None, manager_due: date | None) -> dict:
    s.require("appraisal.manage")
    self_due = self_due or s.today + timedelta(days=7)
    manager_due = manager_due or self_due + timedelta(days=7)
    if manager_due < self_due:
        raise DomainError("Hạn của quản lý phải sau hạn tự đánh giá.")
    await s.run("SELECT hr.appraisal_open(%s,%s,%s)", code, self_due, manager_due)
    return await _roster(s, code)


async def sync(s: Session, code: str | None) -> dict:
    s.require("appraisal.manage")
    code = (await _cycle(s, code))["code"]
    await s.run("SELECT hr.appraisal_sync(%s)", code)
    return await _roster(s, code)


async def _roster(s: Session, code: str) -> dict:
    c = await _cycle(s, code)
    n = await s.one("SELECT count(*) AS n FROM hr.appraisals WHERE cycle=%s", code)
    out = await s.all(
        """SELECT e.code || ' - ' || e.full_name AS employee FROM hr.employees e WHERE e.hire_date <= current_date
             AND (e.termination_date IS NULL OR e.termination_date >= current_date)
             AND NOT EXISTS (SELECT 1 FROM hr.appraisals a WHERE a.cycle=%s AND a.employee_id=e.id) ORDER BY 1 LIMIT 51""", code)
    return c | {"participants": n["n"], "not_included": [r["employee"] for r in out[:50]], "not_included_more": len(out) > 50,
                "not_included_why": "Không có quản lý trực tiếp, đang thử việc, chưa có hợp đồng chính thức trong kỳ, hoặc vào làm sau kỳ.",
                "managers_without_permission": [r["manager"] for r in await s.all("SELECT * FROM hr.appraisal_unready_managers(%s)", code)]}


async def self_assess(s: Session, code: str | None, rating: str, comment: str) -> dict:
    c = await _cycle(s, code)
    await s.run("SELECT hr.appraisal_self(%s,%s,%s)", c["code"], rating, comment)
    return {"cycle": c["code"], "self_rating": rating, "result": "saved", "next_step": "Quản lý trực tiếp xếp loại. Kết quả hiện sau khi tổng giám đốc duyệt."}


async def rate(s: Session, code: str | None, emp_code: str, rating: str, feedback: str, internal: str | None, recommendation: str) -> dict:
    c = await _cycle(s, code)
    emp = await s.employee(emp_code, "appraisal.rate")
    if rating == "C" and recommendation != "none":
        raise DomainError("Xếp loại C thì không đề xuất tăng lương, tăng bậc.")
    await s.run("SELECT hr.appraisal_rate(%s,%s,%s,%s,%s,%s)", c["code"], emp["id"], rating, feedback, internal, recommendation)
    left = await s.one("""SELECT count(*) AS n FROM hr.appraisals a WHERE a.cycle=%s AND a.manager_id=%s AND NOT EXISTS (
                            SELECT 1 FROM hr.appraisal_ratings r WHERE r.cycle=a.cycle AND r.employee_id=a.employee_id)""", c["code"], s.employee_id)
    return {"cycle": c["code"], "employee": emp["code"], "rating": rating, "recommendation": RECOMMEND[recommendation], "still_to_rate": left["n"],
            "next_step": "Chưa nộp. Khi xếp loại xong cả nhóm, dùng appraisal_submit."}


async def submit(s: Session, code: str | None, note: str | None) -> dict:
    s.require("appraisal.rate")
    c = await _cycle(s, code)
    await s.run("SELECT hr.appraisal_submit(%s,%s)", c["code"], note)
    b = await s.one("SELECT hr.employee_label(parent_id) AS p FROM hr.appraisal_batches WHERE cycle=%s AND manager_id=%s", c["code"], s.employee_id)
    return {"cycle": c["code"], "status": "submitted", "sent_to": b["p"] or "giám đốc nhân sự (khi cả công ty đã nộp đủ)"}


async def send_back(s: Session, code: str | None, manager_code: str, note: str) -> dict:
    c = await _cycle(s, code)
    m = await s.employee(manager_code, "appraisal.read")
    if m["id"] == s.employee_id:
        raise Denied("Không tự trả lại bộ hồ sơ của chính mình.")
    await s.run("SELECT hr.appraisal_return(%s,%s,%s)", c["code"], m["id"], note)
    return {"cycle": c["code"], "returned_to": m["code"], "note": "Bộ này và các bộ phía trên đã mở lại; phải nộp lại từ dưới lên."}


async def review(s: Session, code: str | None, note: str | None) -> dict:
    s.require("appraisal.review")
    c = await _cycle(s, code)
    await s.run("SELECT hr.appraisal_review(%s,%s)", c["code"], note)
    return {"cycle": c["code"], "status": "reviewed", "next_step": "Chờ tổng giám đốc duyệt."}


async def approve(s: Session, code: str | None, note: str | None) -> dict:
    s.require("appraisal.approve")
    c = await _cycle(s, code)
    await s.run("SELECT hr.appraisal_approve(%s,%s)", c["code"], note)
    return {"cycle": c["code"], "status": "approved", "next_step": "Nhân viên đã xem được kết quả. Đề xuất tăng lương, tăng bậc: appraisal_raise_list."}


async def progress(s: Session, code: str | None) -> dict:
    """Mỗi quản lý một dòng; xếp loại chỉ được đếm khi RLS cho thấy (đã nộp, và không phải của chính người xem)."""
    if not s.permissions & {"appraisal.rate", "appraisal.manage", "appraisal.review", "appraisal.approve"}:
        raise Denied("Bạn không có quyền xem tiến độ đánh giá.")
    c = await _cycle(s, code)
    rows = await s.all(
        """SELECT hr.employee_label(b.manager_id) AS manager, hr.employee_label(b.parent_id) AS reports_to, b.status, b.note,
             CASE WHEN b.status='open' THEN b.return_note END AS return_note, t.*
           FROM hr.appraisal_batches b LEFT JOIN (
             SELECT a.manager_id, count(*) AS team, count(a.self_at) AS self_done, count(*) FILTER (WHERE r.rating='A') AS a,
               count(*) FILTER (WHERE r.rating='B') AS b, count(*) FILTER (WHERE r.rating='C') AS c, count(*) FILTER (WHERE r.recommendation<>'none') AS recommendations
             FROM hr.appraisals a LEFT JOIN hr.appraisal_ratings r ON r.cycle=a.cycle AND r.employee_id=a.employee_id WHERE a.cycle=%s GROUP BY 1) t
             ON t.manager_id=b.manager_id
           WHERE b.cycle=%s ORDER BY b.status, 1""", c["code"], c["code"])
    for r in rows:
        del r["manager_id"]
    total = {k: sum(r[k] or 0 for r in rows) for k in ("team", "self_done", "a", "b", "c", "recommendations")}
    return c | {"managers_submitted": sum(r["status"] == "submitted" for r in rows), "managers_total": len(rows), "totals": total,
                "managers": rows[:100], "note": "Không gồm xếp loại của chính bạn và của các nhóm chưa nộp."}


async def team(s: Session, code: str | None, manager_code: str | None, rating: str | None, limit: int, offset: int) -> dict:
    s.require("appraisal.read")
    c = await _cycle(s, code)
    mgr = (await s.employee(manager_code, "appraisal.read"))["id"] if manager_code else None
    rows = await s.all(
        """SELECT hr.employee_label(a.employee_id) AS employee, hr.employee_label(a.manager_id) AS manager, a.self_rating, a.self_comment,
             r.rating, r.feedback, r.internal_comment, r.recommendation, p.final_rating AS previous_rating, count(*) OVER () AS total
           FROM hr.appraisals a LEFT JOIN hr.appraisal_ratings r ON r.cycle=a.cycle AND r.employee_id=a.employee_id
           LEFT JOIN LATERAL (SELECT final_rating FROM hr.appraisals x WHERE x.employee_id=a.employee_id AND x.cycle<a.cycle AND x.final_rating IS NOT NULL
                              ORDER BY x.cycle DESC LIMIT 1) p ON true
           WHERE a.cycle=%s AND a.employee_id IS DISTINCT FROM %s AND (%s::uuid IS NULL OR a.manager_id=%s) AND (%s::text IS NULL OR r.rating=%s)
           ORDER BY a.manager_id IS NOT DISTINCT FROM %s DESC, 2, 1 LIMIT %s OFFSET %s""",
        c["code"], s.employee_id, mgr, mgr, rating, rating, s.employee_id, limit, offset)
    total = rows[0]["total"] if rows else 0
    for r in rows:
        del r["total"]
        r["recommendation"] = RECOMMEND.get(r["recommendation"])
    return {"cycle": c["code"], "status": c["status"], "total": total, "employees": rows}


async def mine(s: Session) -> dict:
    if not s.employee_id:
        raise Denied(NOT_FOUND)
    return {"appraisals": await s.all(
        """SELECT a.cycle, c.status, c.self_due, hr.employee_label(a.manager_id) AS manager, a.self_rating, a.self_comment, a.final_rating, a.final_feedback
           FROM hr.appraisals a JOIN hr.appraisal_cycles c ON c.code=a.cycle WHERE a.employee_id=%s ORDER BY a.cycle DESC LIMIT 10""", s.employee_id),
        "note": "final_rating chỉ có sau khi tổng giám đốc duyệt."}


async def raise_list(s: Session, code: str | None, limit: int, offset: int) -> dict:
    s.require("appraisal.result")
    c = await _cycle(s, code)
    if c["status"] != "approved":
        raise DomainError("Kết quả kỳ này chưa được tổng giám đốc duyệt.")
    rows = await s.all(
        """SELECT hr.employee_label(r.employee_id) AS employee, r.rating, r.recommendation, r.previous_rating, count(*) OVER () AS total
           FROM (SELECT x.*, lag(x.rating) OVER (PARTITION BY x.employee_id ORDER BY x.cycle) AS previous_rating FROM hr.appraisal_results(NULL) x) r
           WHERE r.cycle=%s AND r.recommendation<>'none' ORDER BY r.rating, 1 LIMIT %s OFFSET %s""", c["code"], limit, offset)
    total = rows[0]["total"] if rows else 0
    for r in rows:
        del r["total"]
        r["recommendation"] = RECOMMEND[r["recommendation"]]
    return {"cycle": c["code"], "total": total, "recommendations": rows,
            "note": "Đây là căn cứ, lương CHƯA thay đổi. Chuyên viên lương tạo đề nghị bằng compensation_change_propose (theo ngạch, bậc hoặc số tiền)."}


async def recent(s: Session, employee_id) -> list[dict]:
    """Căn cứ kèm theo đề nghị đổi lương, nếu người xem có quyền appraisal.result."""
    rows = await s.all("SELECT cycle, rating, recommendation FROM hr.appraisal_results(%s) ORDER BY cycle DESC LIMIT 4", employee_id)
    return [r | {"recommendation": RECOMMEND[r["recommendation"]]} for r in rows]


async def my_actions(s: Session) -> list[dict]:
    c = await s.one("SELECT * FROM hr.appraisal_cycles WHERE status<>'approved' ORDER BY code DESC LIMIT 1")
    if not c:
        return []
    out = []
    def add(action: str, due: date | None = None, **kw):
        out.append({"cycle": c["code"], "action": action, "due": due, "overdue": bool(due and due < s.today)} | kw)
    if c["status"] == "open" and s.employee_id:
        me = await s.one("""SELECT self_at FROM hr.appraisals WHERE cycle=%s AND employee_id=%s""", c["code"], s.employee_id)
        if me and not me["self_at"]:
            add("Tự đánh giá: appraisal_self", c["self_due"])
        b = await s.one("SELECT * FROM hr.appraisal_batches WHERE cycle=%s AND manager_id=%s AND status='open'", c["code"], s.employee_id)
        if b and "appraisal.rate" in s.permissions:
            n = await s.one("""SELECT count(*) AS n FROM hr.appraisals a WHERE a.cycle=%s AND a.manager_id=%s AND NOT EXISTS (
                                 SELECT 1 FROM hr.appraisal_ratings r WHERE r.cycle=a.cycle AND r.employee_id=a.employee_id)""", c["code"], s.employee_id)
            k = await s.all("SELECT hr.employee_label(manager_id) AS m FROM hr.appraisal_batches WHERE cycle=%s AND parent_id=%s AND status='open'",
                            c["code"], s.employee_id)
            add("Xếp loại nhóm (appraisal_rate) rồi nộp lên (appraisal_submit)", c["manager_due"], still_to_rate=n["n"],
                waiting_for_managers=[x["m"] for x in k], return_note=b["return_note"])
        if "appraisal.review" in s.permissions and not await s.one("SELECT 1 FROM hr.appraisal_batches WHERE cycle=%s AND status='open' LIMIT 1", c["code"]):
            add("Review kết quả toàn công ty: appraisal_review")
    if c["status"] == "reviewed" and "appraisal.approve" in s.permissions:
        add("Duyệt kết quả toàn công ty: appraisal_approve")
    return out
