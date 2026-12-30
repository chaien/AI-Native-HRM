"""Ngày dùng trong test: 2026-03-02 là thứ hai."""

from datetime import date

import psycopg
import pytest

from hrm import cli
from hrm.domain import attendance
from test_hrm import CNB, NVIT, NVKD, NVKD2, TKD, err

RUN = "00000000-0000-0000-0000-0000000000aa"


@pytest.fixture(scope="module", autouse=True)
def coverage(env):
    """Coi như tháng 3/2026 đã được đồng bộ, để test tự đặt từng lần chấm."""
    from conftest import ADMIN
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("INSERT INTO hr.etl_runs VALUES (%s,'test','2026-03-01','2026-03-31',0,0,0,0,'{}',gen_random_uuid(),'2026-04-02')", (RUN,))


def punch(db, code, *times):
    for t in times:
        db.execute("INSERT INTO hr.attendance_punches(source,source_ref,employee_id,punched_at,run_id) SELECT 'test',%s,id,%s,%s FROM hr.employees WHERE code=%s",
                   (f"{code}{t}", f"{t}+07", RUN, code))


async def day(user, code, d):
    r = await user("attendance_get", employee_code=code, from_date=d, to_date=d)
    return r["days"][0]


async def test_day_calculation(as_, admin_db):
    u = as_("cnb")
    punch(admin_db, NVKD, "2026-03-02 07:55", "2026-03-02 12:10", "2026-03-02 17:05",  # đúng giờ
          "2026-03-03 08:30", "2026-03-03 16:00", "2026-03-04 07:59",                   # muộn + sớm; thiếu chấm ra
          "2026-03-06 13:30", "2026-03-06 17:00", "2026-03-09 08:30", "2026-03-09 16:30", "2026-03-10 09:00", "2026-03-10 16:00",
          "2026-03-12 17:05", "2026-03-13 09:10", "2026-03-07 09:00", "2026-03-07 11:00")  # vào sau giờ nghỉ; thứ bảy
    credit = {d: (await day(u, NVKD, f"2026-03-{d}"))["work_credit"] for d in ("02", "03", "04", "05", "06", "09", "10", "12", "13")}
    assert credit == {"02": 1, "03": 0.5, "04": 0.5, "05": 0, "06": 0.5, "09": 1,  # đúng mốc 8:30 và 16:30 chưa bị trừ
                      "10": 0, "12": 0.5, "13": 0}                                  # hai mốc; quên giờ vào; vào muộn và quên giờ ra
    assert (await day(u, NVKD, "2026-03-12"))["check_in"] is None                   # chấm 17:05 là giờ ra
    f = lambda r: (r["status"], r["late_minutes"], r["early_minutes"], r["worked_minutes"])
    assert f(await day(u, NVKD, "2026-03-02")) == ("ok", 0, 0, 480)
    assert f(await day(u, NVKD, "2026-03-03")) == ("late_or_early", 30, 60, 390)
    assert f(await day(u, NVKD, "2026-03-04")) == ("missing_punch", 0, 0, 0)
    assert f(await day(u, NVKD, "2026-03-05")) == ("absent", 0, 0, 0)
    assert f(await day(u, NVKD, "2026-03-06")) == ("late_or_early", 330, 0, 210)
    sat = await day(u, NVKD, "2026-03-07")
    assert (sat["status"], sat["overtime_minutes"]) == ("day_off", 0)  # có mặt nhưng chưa được duyệt làm thêm
    assert (await day(u, NVKD, "2026-04-01"))["status"] == "no_data"   # chưa đồng bộ thì không bị tính vắng
    assert (await day(u, NVKD, "2026-03-02"))["check_in"].endswith("+07:00")


async def test_who_sees_attendance(as_):
    a = dict(from_date="2026-03-02", to_date="2026-03-06")
    assert (await as_("nvkd")("attendance_get", **a))["employee"].startswith(NVKD)
    assert (await as_("truongkd")("attendance_get", employee_code=NVKD, **a))["days"]
    assert (await as_("hrkd")("attendance_get", employee_code=NVKD, **a))["days"]
    err(await as_("nvkd")("attendance_get", employee_code=NVKD2, **a))   # đồng nghiệp
    err(await as_("hrkd")("attendance_get", employee_code=NVIT, **a))    # HR ngoài phạm vi
    mine = await as_("truongkd")("attendance_summary", year=2026, month=3)
    assert {e["employee"][:7] for e in mine["employees"]} >= {TKD, NVKD, NVKD2} and NVIT not in str(mine)
    unit = await as_("cnb")("attendance_summary", year=2026, month=3, unit_code="CNTT")
    assert [e["employee"][:7] for e in unit["employees"]] == [NVIT]


async def test_leave_and_explanation(as_, admin_db, monkeypatch):
    emp, mgr = as_("nvkd2"), as_("truongkd")
    lid = (await emp("leave_request_create", leave_type="sick", start_date="2026-03-10", end_date="2026-03-10", reason="bệnh riêng tư"))["leave_id"]
    assert (await day(emp, None, "2026-03-10"))["status"] == "absent"
    await mgr("leave_request_decide", leave_id=lid, decision="approve")
    r = await day(as_("cnb"), NVKD2, "2026-03-10")
    assert r["status"] == "leave" and "sick" not in str(r)
    say = lambda u, d, **a: u("attendance_explain", work_date=f"2026-03-{d}", reason="gặp khách hàng", **a)
    punch(admin_db, NVKD2, "2026-03-11 07:50", "2026-03-12 09:00", "2026-03-12 17:00", "2026-03-13 09:00", "2026-03-13 16:00",
          "2026-03-09 08:10", "2026-03-09 17:00")
    assert "17/03" in err(await say(emp, "11", check_out="17:30"))  # quá hạn
    monkeypatch.setattr(attendance, "late_for_deadline", lambda d, today: False)
    # Quên chấm ra
    assert "giờ ra" in err(await say(emp, "11"))
    assert "nghỉ phép bù" in err(await say(emp, "11", check_in="09:00", check_out="16:00"))
    p = await say(emp, "11", check_out="17:30")
    assert "đang chờ" in err(await say(emp, "11", check_out="17:30"))
    err(await emp("change_request_decide", request_id=p["request_id"], decision="approve"))
    seen = await mgr("change_request_get", request_id=p["request_id"])
    assert seen["current"]["status"] == "missing_punch" and seen["proposed"]["check_out"].startswith("2026-03-11T17:30:00")
    assert p["request_id"] in [a.get("request_id") for a in (await mgr("my_task_list"))["attendance_actions"]]
    assert p["request_id"] not in [a.get("request_id") for a in (await as_("nvit")("my_task_list"))["attendance_actions"]]
    await mgr("change_request_decide", request_id=p["request_id"], decision="approve")
    d = await day(emp, None, "2026-03-11")
    assert (d["status"], d["worked_minutes"], d["corrected"], d["check_out"], d["work_credit"]) == ("ok", 480, True, "2026-03-11T17:30:00+07:00", 1)
    # Đi muộn có lý do: giờ giữ nguyên, bị từ chối thì vẫn trừ nửa công, được duyệt thì đủ công
    for decision, credit in (("reject", 0.5), ("approve", 1)):
        p = await say(emp, "12")
        await mgr("change_request_decide", request_id=p["request_id"], decision=decision, note="xem lại")
        d = await day(emp, None, "2026-03-12")
        assert (d["late_minutes"], d["work_credit"]) == (60, credit)
    # Vi phạm cả hai mốc: phải nghỉ phép bù
    assert "nghỉ phép bù" in err(await say(emp, "13"))
    lid = (await emp("leave_request_create", leave_type="annual", start_date="2026-03-13", end_date="2026-03-13"))["leave_id"]
    assert (await day(emp, None, "2026-03-13"))["work_credit"] == 0
    await mgr("leave_request_decide", leave_id=lid, decision="approve")
    assert (await day(emp, None, "2026-03-13"))["status"] == "leave"
    for d in ("09", "10", "14"):  # đủ công, đã có phép, thứ bảy
        assert "không cần giải trình" in err(await say(emp, d))


def test_explanation_deadline():
    d = date
    for day_, last in [(d(2026, 12, 19), d(2027, 1, 16)), (d(2027, 1, 15), d(2027, 1, 16)), (d(2027, 1, 16), None), (d(2027, 1, 18), None),
                       (d(2027, 1, 19), d(2027, 2, 16)), (d(2027, 1, 31), d(2027, 2, 16))]:
        assert attendance.deadline(day_) == last, day_
    assert not attendance.late_for_deadline(d(2027, 1, 4), d(2027, 1, 16)) and attendance.late_for_deadline(d(2027, 1, 4), d(2027, 1, 17))


async def test_special_night_shift(as_, admin_db):
    cnb = as_("cnb")
    night = dict(shift_code="DEM", name="Ca đêm", start_time="22:00", end_time="06:00", work_days=[1, 2, 3, 4, 5, 6])
    err(await as_("hrkd")("shift_create", **night))
    assert "trong ca" in err(await cnb("shift_create", **night, break_start="12:00", break_end="13:00"))
    assert (await cnb("shift_create", **night, break_start="01:30", break_end="02:00"))["ends_next_day"]
    assert "đã tồn tại" in err(await cnb("shift_create", **night))
    err(await as_("hrkd")("shift_assign", employee_code=NVIT, shift_code="DEM", valid_from="2026-03-16"))
    err(await cnb("shift_assign", employee_code=CNB, shift_code="DEM", valid_from="2026-03-16"))  # tự phân ca
    await cnb("shift_assign", employee_code=NVIT, shift_code="DEM", valid_from="2026-03-16", valid_to="2026-03-18")
    # Ba đêm liền rồi về ca hành chính ngay hôm sau: giờ ra 06:00 không bị tính nhầm sang ca ngày
    punch(admin_db, NVIT, "2026-03-16 21:50", "2026-03-17 06:05", "2026-03-17 21:55", "2026-03-18 06:01",
          "2026-03-18 22:10", "2026-03-19 06:00", "2026-03-19 07:58", "2026-03-19 17:00")
    f = lambda r: (r["shift_code"], r["status"], r["late_minutes"], r["worked_minutes"])
    assert f(await day(cnb, NVIT, "2026-03-16")) == ("DEM", "ok", 0, 450)
    assert f(await day(cnb, NVIT, "2026-03-17")) == ("DEM", "ok", 0, 450)
    assert f(await day(cnb, NVIT, "2026-03-18")) == ("DEM", "late_or_early", 10, 440)
    assert f(await day(cnb, NVIT, "2026-03-19")) == ("HC", "ok", 0, 480)
    # Nghỉ phép tính theo ca của người đó: ca DEM làm cả thứ bảy
    await cnb("shift_assign", employee_code=NVIT, shift_code="DEM", valid_from="2027-05-03")
    r = await as_("nvit")("leave_request_create", leave_type="sick", start_date="2027-05-03", end_date="2027-05-09")
    assert r["working_days"] == 6
    await cnb("shift_assign", employee_code=NVIT, shift_code="HC", valid_from="2027-05-10")
    r = await as_("nvit")("leave_request_create", leave_type="sick", start_date="2027-05-10", end_date="2027-05-16")
    assert r["working_days"] == 5


async def test_overtime_three_steps(as_, admin_db):
    mgr, hrd, ceo = as_("truongkd"), as_("giamdoc"), as_("tonggd")
    a = dict(work_date="2026-03-23", start_time="17:30", end_time="20:30", reason="Chốt hồ sơ khách hàng")
    err(await as_("nvkd")("overtime_submit", employee_codes=[NVKD], **a))
    assert "quản lý trực tiếp" in err(await hrd("overtime_submit", employee_codes=[NVKD], **a))  # quản lý gián tiếp
    assert "trùng với ca" in err(await mgr("overtime_submit", employee_codes=[NVKD], **(a | {"start_time": "16:00"})))
    r = await mgr("overtime_submit", employee_codes=[NVKD, NVKD2], **a)
    oid = r["overtime_id"]
    assert "warning" in r  # trình sau giờ bắt đầu
    assert "Trùng" in err(await mgr("overtime_submit", employee_codes=[NVKD], **(a | {"start_time": "19:00", "end_time": "21:00"})))
    # Không nhảy bước, đúng người
    assert "Chưa đúng bước" in err(await ceo("overtime_approve", overtime_id=oid, decision="approve"))
    err(await mgr("overtime_review", overtime_id=oid, decision="endorse"))
    err(await ceo("overtime_review", overtime_id=oid, decision="endorse"))
    assert oid in [x["overtime_id"] for x in (await hrd("my_task_list"))["overtime_actions"]]
    await hrd("overtime_review", overtime_id=oid, decision="endorse", note="hợp lý")
    err(await hrd("overtime_approve", overtime_id=oid, decision="approve"))
    # Có mặt nhưng chưa duyệt xong: chưa công nhận. Về lúc 19:30 nên chỉ được 2 giờ
    punch(admin_db, NVKD, "2026-03-23 07:55", "2026-03-23 19:30")
    assert (await day(mgr, NVKD, "2026-03-23"))["overtime_minutes"] == 0
    assert (await ceo("overtime_approve", overtime_id=oid, decision="approve"))["status"] == "approved"
    d = await day(mgr, NVKD, "2026-03-23")
    assert (d["overtime_minutes"], d["worked_minutes"]) == (120, 480)
    assert (await day(mgr, NVKD2, "2026-03-23"))["overtime_minutes"] == 0  # được duyệt nhưng không có mặt
    # Nhân viên chỉ thấy tên mình trong yêu cầu nhiều người
    own = (await as_("nvkd")("overtime_list", overtime_id=oid))["requests"][0]
    assert [e["employee"][:7] for e in own["employees"]] == [NVKD]
    assert (await as_("nvit")("overtime_list", overtime_id=oid))["requests"] == []
    err(await mgr("overtime_cancel", overtime_id=oid))  # đã diễn ra


async def test_overtime_reject_frees_slot_and_warns(as_):
    mgr, hrd = as_("truongkd"), as_("giamdoc")
    a = dict(employee_codes=[NVKD2], start_time="08:00", end_time="20:00", reason="Dự án gấp")
    oid = (await mgr("overtime_submit", work_date="2026-05-02", **a))["overtime_id"]
    assert "lý do" in err(await hrd("overtime_review", overtime_id=oid, decision="reject"))
    await hrd("overtime_review", overtime_id=oid, decision="reject", note="không cần thiết")
    ids = [(await mgr("overtime_submit", work_date=d, **a))["overtime_id"] for d in ("2026-05-02", "2026-05-03", "2026-05-09", "2026-05-10")]
    last = (await hrd("overtime_list", overtime_id=ids[-1]))["requests"][0]
    assert last["employees"][0]["month_hours"] == 48 and "40 giờ/tháng" in last["limit_warnings"][0]
    for i in ids:
        assert (await mgr("overtime_cancel", overtime_id=i))["status"] == "cancelled"


async def test_etl_simulated(as_, env, admin_db):
    cnb = as_("cnb")
    a = dict(from_date="2026-06-01", to_date="2026-06-14")
    err(await as_("hrkd")("attendance_sync_run", **a))
    err(await cnb("attendance_sync_run", from_date="2026-01-01", to_date="2026-06-01"))
    r = await cnb("attendance_sync_run", **a)
    assert r["loaded"] > 50 and r["unmatched"] == 10 and r["unmatched_badges"] == ["KHACH01"] and "GIẢ LẬP" in r["warning"]
    again = await cnb("attendance_sync_run", **a)
    assert again["loaded"] == 0 and again["duplicates"] == r["loaded"]
    st = {d["status"] for d in (await cnb("attendance_get", employee_code=NVKD, **a))["days"]}
    assert "no_data" not in st and "ok" in st and "day_off" in st
    # Tài khoản máy chạy theo lịch: nạp được, không đọc được gì
    out = await cli.etl_attendance(env.cfg, *map(__import__("datetime").date.fromisoformat, ("2026-06-15", "2026-06-16")))
    assert out["loaded"] > 0
    assert admin_db.execute("SELECT count(*) FROM hr.audit_log WHERE tool='cli:etl-attendance'").fetchone()[0] == 1
    with psycopg.connect(env.app_url) as c:
        c.execute("SELECT * FROM hr.begin_session('svc-etl')")
        for t in ("employees", "attendance_punches", "compensation"):
            assert c.execute(f"SELECT count(*) FROM hr.{t}").fetchone()[0] == 0


async def test_db_blocks_shortcuts(env, as_):
    oid = (await as_("truongkd")("overtime_submit", employee_codes=[NVKD], work_date="2026-05-16", start_time="08:00", end_time="10:00",
                                 reason="thử"))["overtime_id"]
    emp = f"(SELECT id FROM hr.employees WHERE code='{NVKD}')"
    me = "hr.my_employee_id()"
    for who, q in [
        ("tonggd", f"UPDATE hr.overtime_requests SET status='approved', approved_by=hr.me() WHERE id={oid}"),
        ("truongkd", f"UPDATE hr.overtime_requests SET status='reviewed', reviewed_by=hr.me() WHERE id={oid}"),
        ("truongkd", f"UPDATE hr.overtime_requests SET end_at=end_at + interval '1 hour' WHERE id={oid}"),
        ("giamdoc", f"INSERT INTO hr.overtime_employees(request_id,employee_id) VALUES ({oid},{emp})"),
        ("nvkd", f"INSERT INTO hr.attendance_punches(source,source_ref,employee_id,punched_at,run_id) VALUES ('x','x',{me},now(),'{RUN}')"),
        ("cnb", "UPDATE hr.attendance_punches SET punched_at=now()"), ("cnb", "DELETE FROM hr.attendance_punches"),
        ("giamdoc", f"INSERT INTO hr.attendance_corrections VALUES ({me},'2026-03-02',now(),NULL,1)"),
        ("nvkd", f"INSERT INTO hr.shift_assignments(employee_id,shift_code,valid_from,assigned_by) VALUES ({me},'HC','2026-01-01',hr.me())"),
        ("nvkd", f"SELECT * FROM hr.shift_windows(ARRAY[{me}],'2026-03-01','2026-03-02')")]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (f"demo-{who}",))
            c.execute(q)
    await as_("truongkd")("overtime_cancel", overtime_id=oid)
