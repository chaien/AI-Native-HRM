"""Chặng 7: nghỉ việc. Mọi thay đổi do các hàm hr.resignation_*, hr.exit_record, hr.offboarding_* trong database thực hiện."""

from datetime import date
from decimal import Decimal

from . import changes
from .context import NOT_FOUND, Denied, DomainError, Session

CATEGORY = {"asset": "tài sản", "work": "công việc", "debt": "công nợ"}


async def submit(s: Session, last_day: date, reason: str) -> dict:
    s.require("resignation.submit")
    r = await s.one("SELECT * FROM hr.resignation_submit(%s,%s)", last_day, reason)
    out = {"resignation_id": r["id"], "status": r["status"], "last_day": r["last_day"], "next_step": "Chờ quản lý trực tiếp xác nhận, giám đốc nhân sự review, "
           "rồi tổng giám đốc duyệt. Có thể rút đơn khi chưa được duyệt."}
    if last_day < r["earliest_day"]:
        out["warning"] = f"Chưa đủ thời gian báo trước theo luật: sớm nhất là {r['earliest_day']:%d/%m/%Y}. Đơn vẫn được trình; cần công ty đồng ý."
    return out


async def withdraw(s: Session) -> dict:
    s.require("resignation.submit")
    r = await s.one("SELECT hr.resignation_withdraw() AS id")
    return {"resignation_id": r["id"], "status": "withdrawn"}


async def _successor(s: Session, emp: dict, code: str | None) -> dict:
    if not code:
        return {}
    m = await s.employee(code)
    if m["id"] == emp["id"] or m["termination_date"]:
        raise DomainError("Người tiếp nhận đội phải là người khác và không trong diện nghỉ việc.")
    # Nhân viên cấp dưới gián tiếp nhận đội sẽ tạo vòng lặp quản lý
    if m["manager_id"] != emp["id"] and await s.one(
        """WITH RECURSIVE up AS (SELECT manager_id AS id FROM hr.employees WHERE id=%s UNION
             SELECT e.manager_id FROM hr.employees e JOIN up ON e.id=up.id) SELECT 1 FROM up WHERE id=%s""", m["id"], emp["id"]):
        raise DomainError("Người tiếp nhận không được là cấp dưới gián tiếp của người nghỉ.")
    return {"successor": m["code"]}


async def confirm(s: Session, code: str, comment: str, successor: str | None) -> dict:
    emp = await s.employee(code, "resignation.confirm")
    if s.employee_id is None or emp["manager_id"] != s.employee_id:
        raise Denied(f"{emp['code']}: chỉ quản lý trực tiếp được xác nhận.")
    r = await s.one("SELECT * FROM hr.resignations WHERE employee_id=%s AND status='submitted'", emp["id"])
    if not r:
        raise DomainError("Không có đơn nghỉ việc nào chờ xác nhận.")
    p = {"resignation_id": r["id"], "last_day": r["last_day"].isoformat(), "earliest_day_by_law": r["earliest_day"].isoformat(),
         "short_notice": r["last_day"] < r["earliest_day"]} | await _successor(s, emp, successor)
    return await changes.propose(s, "resignation", f"{emp['code']} xin nghỉ việc, ngày làm cuối {r['last_day']:%d/%m/%Y}"
                                 + (" (báo trước chưa đủ theo luật)" if p["short_notice"] else ""), p, comment, emp["id"])


async def propose_termination(s: Session, code: str, last_day: date, successor: str | None, reason: str) -> dict:
    emp = await s.employee(code, "employee.terminate.propose")
    if last_day < emp["hire_date"]:
        raise DomainError("Ngày làm việc cuối trước ngày vào làm.")
    return await changes.propose(s, "termination", f"Cho {emp['code']} nghỉ việc, ngày làm cuối {last_day}",
                                 {"last_day": last_day.isoformat()} | await _successor(s, emp, successor), reason, emp["id"])


@changes.applier("resignation")
@changes.applier("termination")
async def _apply(s: Session, req: dict) -> dict:
    await s.run("SELECT hr.exit_record(%s)", req["id"])
    return {"last_day": req["payload"]["last_day"], "next_step": "Đã mở bàn giao tài sản, công việc, công nợ: offboarding_get. Từ ngày làm việc cuối, chuyên viên lương làm quyết toán: settlement_calculate."}


async def get(s: Session, code: str | None) -> dict:
    s.require("offboarding.read")
    emp = await s.employee(code, "offboarding.read") if code else await s.one("SELECT * FROM hr.employees WHERE id=%s", s.employee_id)
    if not emp:
        raise Denied(NOT_FOUND)
    out: dict = {"employee": f"{emp['code']} - {emp['full_name']}", "resignations": await s.all(
        """SELECT id AS resignation_id, last_day, reason, earliest_day AS earliest_day_by_law, last_day < earliest_day AS short_notice, status, decision_note, submitted_at
           FROM hr.resignations WHERE employee_id=%s ORDER BY id DESC LIMIT 5""", emp["id"])}
    o = await s.one("SELECT last_day, hr.employee_label(successor_id) AS team_successor, team_error FROM hr.offboardings WHERE employee_id=%s", emp["id"])
    if not o:
        return out | {"offboarding": None}
    items = await s.all("""SELECT id AS item_id, category, title, status, amount, note, hr.user_label(updated_by) AS updated_by, updated_at,
                             hr.can_offboard(category, employee_id) AS you_can_confirm FROM hr.offboarding_items WHERE employee_id=%s ORDER BY id""", emp["id"])
    out["offboarding"] = o | {"items": items, "all_done": all(i["status"] == "done" for i in items)}
    out["offboarding"] |= await s.one("SELECT hr.settlement_due(%s) AS final_pay_by", o["last_day"])
    if lv := await s.one("SELECT * FROM hr.leave_at_exit(%s,%s)", emp["id"], o["last_day"]):
        out["leave"] = {"annual_leave_earned": lv["earned"], "annual_leave_used": lv["used"], "annual_leave_to_be_paid": lv["unused"]}
    return out


async def overview(s: Session, only_open: bool, limit: int) -> dict:
    s.require("offboarding.read")
    rows = await s.all(
        """SELECT hr.employee_label(o.employee_id) AS employee, o.last_day, o.last_day < current_date AS left_already, i.done, i.total, i.issues, i.debt, o.team_error
           FROM hr.offboardings o JOIN (SELECT employee_id, count(*) FILTER (WHERE status='done') AS done, count(*) AS total, count(*) FILTER (WHERE status='issue') AS issues,
             coalesce(sum(amount),0) AS debt FROM hr.offboarding_items GROUP BY 1) i USING (employee_id)
           WHERE NOT %s OR i.done < i.total ORDER BY o.last_day LIMIT %s""", only_open, limit)
    waiting = await s.all("""SELECT hr.employee_label(employee_id) AS employee, last_day, last_day < earliest_day AS short_notice, status FROM hr.resignations
                             WHERE status IN ('submitted','confirmed') ORDER BY last_day LIMIT %s""", limit)
    return {"resignations_in_process": waiting, "handovers": rows}


async def add_item(s: Session, code: str, category: str, title: str) -> dict:
    emp = await s.employee(code, "offboarding.read")
    if not await s.one("SELECT 1 FROM hr.offboardings WHERE employee_id=%s", emp["id"]):
        raise DomainError("Nhân viên này chưa có quyết định nghỉ việc.")
    if not (await s.one("SELECT hr.can_offboard(%s,%s) AS ok", category, emp["id"]))["ok"]:
        raise Denied(f"Bạn không phụ trách bàn giao {CATEGORY[category]} của người này.")
    r = await s.one("SELECT hr.offboarding_item_save(NULL,%s,%s,%s,NULL,NULL,NULL) AS id", emp["id"], category, title)
    return {"item_id": r["id"], "status": "pending"}


async def update_item(s: Session, item_id: int, status: str, amount: Decimal | None, note: str | None) -> dict:
    i = await s.one("SELECT * FROM hr.offboarding_items WHERE id=%s", item_id)
    if not i:
        raise Denied(NOT_FOUND)
    if not (await s.one("SELECT hr.can_offboard(%s,%s) AS ok", i["category"], i["employee_id"]))["ok"]:
        raise Denied(f"Bạn không phụ trách bàn giao {CATEGORY[i['category']]} của người này.")
    if status == "issue" and not (note or "").strip():
        raise DomainError("Cần ghi rõ vướng mắc.")
    await s.run("SELECT hr.offboarding_item_save(%s,NULL,NULL,NULL,%s,%s,%s)", item_id, status, amount, note)
    left = await s.one("SELECT count(*) AS n FROM hr.offboarding_items WHERE employee_id=%s AND status<>'done'", i["employee_id"])
    return {"item_id": item_id, "status": status, "items_left": left["n"]}


async def my_actions(s: Session) -> list[dict]:
    out = []
    if "resignation.confirm" in s.permissions and s.employee_id:
        out += await s.all("""SELECT e.code AS employee_code, e.full_name, r.last_day, r.last_day < r.earliest_day AS short_notice, 'Xác nhận đơn nghỉ việc: resignation_confirm' AS action
                              FROM hr.resignations r JOIN hr.employees e ON e.id=r.employee_id WHERE r.status='submitted' AND e.manager_id=%s ORDER BY r.last_day""", s.employee_id)
    if s.permissions & {"offboarding.asset", "offboarding.work", "offboarding.debt"}:
        out += await s.all("""SELECT i.id AS item_id, hr.employee_label(i.employee_id) AS employee, i.title, i.status, o.last_day AS due, o.last_day < current_date AS overdue,
                                'Xác nhận bàn giao: offboarding_item_update' AS action
                              FROM hr.offboarding_items i JOIN hr.offboardings o USING (employee_id) WHERE i.status<>'done' AND hr.can_offboard(i.category, i.employee_id)
                              ORDER BY o.last_day, i.id LIMIT 50""")
    return out
