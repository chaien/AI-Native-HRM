"""Chặng 3: ca làm việc, đồng bộ chấm công (Transform + Load), bảng công, giải trình công."""

from datetime import date, datetime, time, timedelta
from uuid import uuid4

from hrm.integrations.attendance_source import AttendanceSource, RosterEntry, SourceError

from . import changes
from .context import Denied, DomainError, Session

MAX_SYNC_DAYS = 31


# ----- Ca -----
async def shifts(s: Session) -> list[dict]:
    return await s.all(
        """SELECT code, name, to_char(start_time,'HH24:MI') AS start_time, to_char(end_time,'HH24:MI') AS end_time,
             to_char(break_start,'HH24:MI') AS break_start, to_char(break_end,'HH24:MI') AS break_end, work_days, is_default
           FROM hr.shifts ORDER BY is_default DESC, code""")


async def create_shift(s: Session, code: str, name: str, start: time, end: time, b_start: time | None, b_end: time | None,
                       work_days: list[int]) -> dict:
    s.require("attendance.shift")
    code = code.strip().upper()
    if (b_start is None) != (b_end is None):
        raise DomainError("Cần nêu cả giờ bắt đầu và kết thúc nghỉ giữa ca, hoặc bỏ trống cả hai.")
    if b_start is not None:
        def pos(t: time) -> int:  # phút tính từ đầu ca
            return ((t.hour - start.hour) * 60 + t.minute - start.minute) % 1440
        if not 0 < pos(b_start) < pos(b_end) < pos(end):
            raise DomainError("Giờ nghỉ phải nằm trong ca.")
    if await s.one("SELECT 1 FROM hr.shifts WHERE code=%s", code):
        raise DomainError("Mã ca đã tồn tại. Ca không sửa được giờ (sẽ làm đổi công quá khứ); hãy tạo mã mới rồi phân lại ca.")
    await s.run("INSERT INTO hr.shifts(code,name,start_time,end_time,break_start,break_end,work_days) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                code, name, start, end, b_start, b_end, sorted(set(work_days)))
    return {"shift_code": code, "ends_next_day": end <= start, "result": "created"}


async def assign_shift(s: Session, code: str, shift_code: str, valid_from: date, valid_to: date | None) -> dict:
    emp = await s.employee(code, "attendance.manage")
    if emp["id"] == s.employee_id:
        raise Denied("Không được tự phân ca cho chính mình.")
    if valid_to and valid_to < valid_from:
        raise DomainError("Ngày kết thúc trước ngày bắt đầu.")
    shift = await s.one("SELECT code, is_default FROM hr.shifts WHERE code=%s", shift_code.strip().upper())
    if not shift:
        raise DomainError(f"Không có ca '{shift_code}'. Xem shift_list.")
    if await s.one("SELECT 1 FROM hr.shift_assignments WHERE employee_id=%s AND valid_from > %s AND (%s::date IS NULL OR valid_from <= %s)",
                   emp["id"], valid_from, valid_to, valid_to):
        raise DomainError("Đã có phân ca bắt đầu sau ngày này trong khoảng đang chọn; hãy phân ca từ ngày đó trước.")
    # Phân ca cũ còn hiệu lực thì kết thúc ngay trước ngày mới
    await s.run("DELETE FROM hr.shift_assignments WHERE employee_id=%s AND valid_from=%s", emp["id"], valid_from)
    await s.run("""UPDATE hr.shift_assignments SET valid_to=%s WHERE employee_id=%s AND valid_from < %s
                   AND (valid_to IS NULL OR valid_to >= %s)""", valid_from - timedelta(days=1), emp["id"], valid_from, valid_from)
    if not shift["is_default"]:
        await s.run("INSERT INTO hr.shift_assignments(employee_id,shift_code,valid_from,valid_to,assigned_by) VALUES (%s,%s,%s,%s,%s)",
                    emp["id"], shift["code"], valid_from, valid_to, s.user_id)
    return {"employee": emp["code"], "shift_code": shift["code"], "valid_from": valid_from, "valid_to": valid_to,
            "note": "Ngoài thời gian được phân ca riêng, nhân viên theo ca mặc định."}


# ----- ETL -----
async def sync(s: Session, source: AttendanceSource | None, from_date: date, to_date: date) -> dict:
    s.require("attendance.import")
    if source is None:
        raise DomainError("Chưa cấu hình nguồn chấm công (HR_ATTENDANCE_SOURCE).")
    if to_date < from_date or to_date > s.today:
        raise DomainError("Khoảng ngày không hợp lệ (không được sau hôm nay).")
    if (to_date - from_date).days >= MAX_SYNC_DAYS:
        raise DomainError(f"Mỗi lần đồng bộ tối đa {MAX_SYNC_DAYS} ngày.")
    # Ngày có người đi làm mà nguồn không có dòng nào: gần như chắc là máy chưa đẩy dữ liệu. Không ghi nhận ngày đó
    # là đã đồng bộ, để nhân viên không bị tính vắng oan; các ngày còn lại gom thành từng đoạn liền nhau.
    segments: list[tuple[date, date, list]] = []
    empty: list[date] = []
    for i in range((to_date - from_date).days + 1):
        day = from_date + timedelta(days=i)
        roster = [RosterEntry(**r) for r in await s.all("SELECT * FROM hr.etl_roster(%s)", day)]
        try:
            raw = await source.extract(day, roster)
        except SourceError as e:
            raise DomainError(str(e)) from e
        if not raw and any(r.working for r in roster):
            empty.append(day)
        elif segments and segments[-1][1] == day - timedelta(days=1):
            segments[-1] = (segments[-1][0], day, segments[-1][2] + raw)
        else:
            segments.append((day, day, raw))
    out = {"source": source.name, "from_date": from_date, "to_date": to_date, "extracted": 0, "loaded": 0, "duplicates": 0, "unmatched": 0}
    unmatched: set[str] = set()
    for first, last, raw in segments:
        counts, missing = await _load(s, source.name, first, last, raw)
        unmatched |= missing
        for k, v in counts.items():
            out[k] += v
    out["unmatched_badges"] = sorted(unmatched)[:20]
    out["days_without_data"] = empty
    if source.name == "simulated":
        out["warning"] = "DỮ LIỆU GIẢ LẬP, không phải công thật."
    elif empty:
        out["warning"] = "Nguồn không có lần chấm nào trong days_without_data nên các ngày này CHƯA được ghi nhận. Kiểm tra máy chấm công, hoặc khai báo ngày nghỉ lễ, rồi đồng bộ lại."
    return out


async def _load(s: Session, source: str, first: date, last: date, raw: list) -> tuple[dict, set[str]]:
    # Transform: chuẩn hoá mã, nối với nhân viên, tách bản ghi không khớp
    badges = {p.badge.strip().upper() for p in raw}
    ids = {r["badge"]: r["employee_id"] for r in await s.all("SELECT * FROM hr.etl_resolve(%s)", list(badges))}
    good = [p for p in raw if p.badge.strip().upper() in ids]
    # Load
    run_id = uuid4()
    loaded = await s.run(
        """INSERT INTO hr.attendance_punches(source, source_ref, employee_id, punched_at, run_id)
           SELECT %s, ref, emp, at, %s FROM unnest(%s::text[], %s::uuid[], %s::timestamptz[]) x(ref, emp, at) ON CONFLICT DO NOTHING""",
        source, run_id, [p.ref for p in good], [ids[p.badge.strip().upper()] for p in good], [p.at for p in good])
    missing = badges - ids.keys()
    counts = {"extracted": len(raw), "loaded": loaded, "duplicates": len(good) - loaded, "unmatched": len(raw) - len(good)}
    await s.run(
        """INSERT INTO hr.etl_runs(id,source,from_date,to_date,extracted,loaded,duplicates,unmatched,unmatched_badges,started_by)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", run_id, source, first, last, *counts.values(), sorted(missing)[:20], s.user_id)
    return counts, missing


async def sync_history(s: Session, limit: int) -> list[dict]:
    s.require("attendance.import")
    return await s.all("""SELECT source, from_date, to_date, extracted, loaded, duplicates, unmatched, unmatched_badges,
                            hr.user_label(started_by) AS started_by, finished_at FROM hr.etl_runs ORDER BY finished_at DESC LIMIT %s""", limit)


# ----- Bảng công -----
async def daily(s: Session, code: str | None, from_date: date, to_date: date) -> dict:
    if not 0 <= (to_date - from_date).days <= 61:
        raise DomainError("Khoảng ngày không hợp lệ (tối đa 62 ngày).")
    if code:
        emp = await s.employee(code, "attendance.read")
    else:
        s.require("attendance.read")
        emp = await s.one("SELECT * FROM hr.employees WHERE id=%s", s.employee_id)
        if not emp:
            raise DomainError("Tài khoản của bạn không gắn với hồ sơ nhân viên; hãy nêu mã nhân viên.")
    rows = await s.all("SELECT * FROM hr.attendance_days(%s, %s, %s) ORDER BY day", [emp["id"]], from_date, to_date)
    for r in rows:
        del r["employee_id"], r["late_limit"], r["early_limit"]
    return {"employee": f"{emp['code']} - {emp['full_name']}", "days": rows}


async def summary(s: Session, year: int, month: int, unit_code: str | None, only_issues: bool, limit: int) -> dict:
    s.require("attendance.read")
    unit = (await s.unit(unit_code))["id"] if unit_code else None
    first = date(year, month, 1)
    last = min((first + timedelta(days=31)).replace(day=1) - timedelta(days=1), s.today)
    if last < first:
        raise DomainError("Tháng chưa bắt đầu.")
    ids = None
    if unit:
        ids = [r["id"] for r in await s.all(
            """WITH RECURSIVE t AS (SELECT %s::uuid AS id UNION SELECT c.id FROM hr.org_units c JOIN t ON c.parent_id=t.id)
               SELECT id FROM hr.employees WHERE org_unit_id IN (SELECT id FROM t)""", unit)]
    rows = await s.all(
        """SELECT *, count(*) OVER () AS total FROM (
             SELECT hr.employee_label(employee_id) AS employee,
               count(*) FILTER (WHERE status NOT IN ('day_off','holiday')) AS scheduled_days,
               count(*) FILTER (WHERE work_credit > 0) AS worked_days, coalesce(sum(work_credit), 0) AS credited_days,
               count(*) FILTER (WHERE work_credit = 0.5) AS half_deducted_days, count(*) FILTER (WHERE work_credit = 0) AS full_deducted_days,
               round(sum(worked_minutes)/60.0, 2) AS worked_hours, round(sum(overtime_minutes)/60.0, 2) AS overtime_hours,
               count(*) FILTER (WHERE late_minutes > 0) AS late_times, sum(late_minutes) AS late_minutes, sum(early_minutes) AS early_minutes,
               count(*) FILTER (WHERE status='leave') AS leave_days, count(*) FILTER (WHERE status='absent') AS absent_days,
               count(*) FILTER (WHERE status='missing_punch') AS missing_punch_days, count(*) FILTER (WHERE status='no_data') AS no_data_days
             FROM hr.attendance_days(%s, %s, %s) GROUP BY employee_id) x
           WHERE NOT %s OR absent_days + missing_punch_days + late_times + early_minutes > 0
           ORDER BY half_deducted_days + 2 * full_deducted_days DESC, late_minutes DESC, employee LIMIT %s""", ids, first, last, only_issues, limit)
    total = rows[0]["total"] if rows else 0
    for r in rows:
        del r["total"]
    return {"from_date": first, "to_date": last, "total_employees": total, "employees": rows}


# ----- Giải trình công (đi theo quy trình hai người: nhân viên giải trình, quản lý duyệt) -----
def deadline(day: date) -> date | None:
    """Hạn gửi giải trình: trước ngày 17 của kỳ lương chứa `day` (kỳ 19-18).
    Công ngày 16-18 không kịp hạn đó nên được gửi tới khi bảng lương được trình (None)."""
    if 16 <= day.day <= 18:
        return None
    m = (day.replace(day=1) + timedelta(days=32)) if day.day >= 19 else day
    return m.replace(day=16)


def late_for_deadline(day: date, today: date) -> bool:
    d = deadline(day)
    return d is not None and today > d


def _near(day: date, t: time, limit: datetime) -> datetime:
    """Giờ `t` thuộc ngày công `day` hay sang hôm sau (ca đêm): chọn thời điểm gần mốc của ca hơn."""
    a = datetime.combine(day, t, limit.tzinfo)
    return min(a, a + timedelta(days=1), key=lambda x: abs(x - limit))


async def propose_explanation(s: Session, day: date, check_in: time | None, check_out: time | None, reason: str) -> dict:
    emp = await s.one("SELECT * FROM hr.employees WHERE id=%s", s.employee_id)
    if not emp:
        raise DomainError("Tài khoản của bạn không gắn với hồ sơ nhân viên.")
    r = await s.one("SELECT * FROM hr.attendance_days(%s, %s, %s)", [emp["id"]], day, day) if day <= s.today else None
    if not r or r["status"] in ("day_off", "holiday", "leave", "pending"):
        raise DomainError("Ngày này không cần giải trình (ngày nghỉ, đã có phép, hoặc ca chưa kết thúc).")
    if r["status"] == "no_data":
        raise DomainError("Ngày này chưa có dữ liệu từ máy chấm công; hãy chờ đồng bộ xong rồi giải trình.")
    if r["work_credit"] == 1:
        raise DomainError("Ngày này đã đủ công, không cần giải trình.")
    if late_for_deadline(day, s.today):
        raise DomainError(f"Đã quá hạn: công ngày {day:%d/%m} phải giải trình trước ngày 17/{deadline(day):%m}. "
                          "Nếu kỳ lương chưa khoá, vẫn có thể xin nghỉ phép bù bằng leave_request_create.")
    if await s.one("""SELECT 1 FROM hr.change_requests WHERE kind='attendance_correction' AND status='pending' AND target_employee_id=%s
                      AND payload->>'work_date'=%s""", emp["id"], day.isoformat()):
        raise DomainError("Đã có giải trình cho ngày này đang chờ quản lý duyệt.")
    i = _near(day, check_in, r["late_limit"]) if check_in else None
    o = _near(day, check_out, r["early_limit"]) if check_out else None
    t_in, t_out = i or r["check_in"], o or r["check_out"]
    if not t_in or not t_out:
        raise DomainError(f"Máy không ghi nhận giờ {'vào' if not t_in else 'ra'}: cần nêu giờ thực tế trong giải trình.")
    if t_out <= t_in:
        raise DomainError("Giờ ra phải sau giờ vào.")
    if t_in >= r["late_limit"] + timedelta(minutes=1) and t_out < r["early_limit"]:
        raise DomainError(f"Vừa vào sau {r['late_limit']:%H:%M} vừa ra trước {r['early_limit']:%H:%M}: không giải trình được, "
                          "phải xin nghỉ phép bù cho ngày này bằng leave_request_create.")
    return await changes.propose(
        s, "attendance_correction", f"Giải trình công {emp['code']} ngày {day}",
        {"work_date": day.isoformat(), "check_in": i.isoformat() if i else None, "check_out": o.isoformat() if o else None}, reason, emp["id"])


@changes.applier("attendance_correction")
async def _apply_correction(s: Session, req: dict) -> None:
    p = req["payload"]
    # Có dòng ở đây nghĩa là giải trình đã được duyệt; lần sau chỉ ghi đè phần giờ được nêu
    await s.run(
        """INSERT INTO hr.attendance_corrections VALUES (%s,%s,%s,%s,%s) ON CONFLICT (employee_id, work_date) DO UPDATE
           SET check_in=coalesce(excluded.check_in, attendance_corrections.check_in),
               check_out=coalesce(excluded.check_out, attendance_corrections.check_out), change_request_id=excluded.change_request_id""",
        req["target_employee_id"], p["work_date"], p["check_in"], p["check_out"], req["id"])


async def my_actions(s: Session) -> list[dict]:
    out = []
    if s.employee_id and "attendance.correct.propose" in s.permissions:
        rows = await s.all(
            """SELECT a.* FROM hr.attendance_days(%s, current_date - 45, current_date) a WHERE a.work_credit < 1
                 AND NOT EXISTS (SELECT 1 FROM hr.payroll_periods p WHERE p.status IN ('approved','paid') AND a.day BETWEEN p.from_date AND p.to_date)
                 AND NOT EXISTS (SELECT 1 FROM hr.leave_requests l WHERE l.employee_id=a.employee_id AND l.status='pending' AND a.day BETWEEN l.start_date AND l.end_date)
                 AND NOT EXISTS (SELECT 1 FROM hr.change_requests r WHERE r.kind='attendance_correction' AND r.status='pending'
                                 AND r.target_employee_id=a.employee_id AND r.payload->>'work_date'=a.day::text) ORDER BY a.day""", [s.employee_id])
        for r in rows:
            explain = not late_for_deadline(r["day"], s.today) and (r["work_credit"] > 0 or r["status"] == "absent")
            out.append({"day": r["day"], "status": r["status"], "check_in": r["check_in"], "check_out": r["check_out"],
                        "deducted_if_ignored": 1 - r["work_credit"], "explain_by": deadline(r["day"]) if explain else None,
                        "action": "Giải trình bằng attendance_explain, hoặc xin nghỉ phép bù" if explain else "Xin nghỉ phép bù bằng leave_request_create"})
    if "attendance.correct.approve" in s.permissions:
        out += await s.all(
            """SELECT c.id AS request_id, c.summary, c.reason, 'Duyệt giải trình: change_request_decide' AS action FROM hr.change_requests c
               WHERE c.kind='attendance_correction' AND c.status='pending' AND c.requested_by <> hr.me()
                 AND c.target_employee_id IS DISTINCT FROM hr.my_employee_id() AND hr.can_decide(c.kind, c.target_employee_id) ORDER BY c.id LIMIT 50""")
    return out
