"""Quyết toán nghỉ việc. Kỳ tháng 12/2026: 19/11 - 18/12, 22 ngày công; tháng 11/2026 có 21 ngày làm việc."""

import psycopg
import pytest

from test_hrm import NVIT, NVKD, NVKD2, err
from test_payroll import DEC, attendance, hire, line, miss  # noqa: F401  (attendance là fixture tự chạy)


def leave_on(db, code, day):
    db.execute("UPDATE hr.employees SET termination_date=%s WHERE code=%s", (day, code))


async def flow(as_, code):
    await as_("cnb")("settlement_submit", employee_code=code)
    await as_("giamdoc")("settlement_review", employee_code=code, decision="endorse")
    return await as_("tonggd")("settlement_approve", employee_code=code, decision="approve")


def test_due_and_leave(admin_db):
    def q(sql, *a):
        return admin_db.execute(sql, a).fetchone()[0]
    assert str(q("SELECT hr.settlement_due('2026-12-04')")) == "2026-12-24"
    with admin_db.transaction(force_rollback=True):                       # ngày lễ đẩy hạn
        admin_db.execute("INSERT INTO hr.holidays VALUES ('2026-12-10','x') ON CONFLICT DO NOTHING")
        assert str(q("SELECT hr.settlement_due('2026-12-04')")) == "2026-12-25"

    def earned(day, hired="2024-01-15", override=None):
        with admin_db.transaction(force_rollback=True):
            admin_db.execute("UPDATE hr.employees SET hire_date=%s WHERE code=%s", (hired, NVKD))
            if override:
                admin_db.execute("INSERT INTO hr.leave_entitlements SELECT id,'annual',2026,%s FROM hr.employees WHERE code=%s", (override, NVKD))
            return float(q("SELECT earned FROM hr.final_leave((SELECT id FROM hr.employees WHERE code=%s), %s)", NVKD, day))
    assert earned("2026-12-04") == 11                                      # tháng 12 làm chưa tới nửa tháng
    assert earned("2026-12-31") == 12
    assert earned("2026-05-29", hired="2023-05-01") == 5.42                # 13 ngày/năm vì đủ 3 năm; không làm tròn thành ngày
    assert earned("2026-09-30", hired="2026-07-20") == 2                   # tháng 7 chưa tới nửa tháng
    assert earned("2026-09-30", hired="2026-07-01", override=9) == 4.5     # quỹ nhập tay cho 6 tháng cuối năm
    assert earned("2026-06-30", override=20) == 10


async def test_settlement_flow(as_, admin_db):
    cnb, hrd, ceo = as_("cnb"), as_("giamdoc"), as_("tonggd")
    a = dict(employee_code=NVKD)
    assert "chưa có quyết định" in err(await cnb("settlement_calculate", **a))
    await cnb("payroll_calculate", **DEC)
    leave_on(admin_db, NVKD, "2026-12-04")
    err(await hrd("settlement_calculate", **a))                            # không có quyền tính
    r = await cnb("settlement_calculate", **a)
    # 23tr x 12/22 công; tháng 12 nghỉ từ 14 ngày nên không đóng bảo hiểm; dưới mức chịu thuế
    assert (r["month"], r["due_by"], r["wages"]["paid_days"], r["wages"]["net"]) == ("2026-12", "2026-12-24", 12, 12_545_455)
    # 23tr / 21 ngày công tháng 11 x 11 ngày phép
    assert (r["leave_days"], r["leave_month_days"], r["leave_pay"], r["net_total"]) == (11, 21, 12_047_619, 24_593_074)
    # Đã tách khỏi bảng lương tháng
    p = await cnb("payroll_calculate", **DEC)
    assert (await cnb("payroll_lines", employee_code=NVKD, **DEC))["total"] == 0 and p["separate_settlements"] == {"employees": 1, "net": 24_593_074}

    assert "Chưa đúng bước" in err(await hrd("settlement_review", decision="endorse", **a))
    # Nghỉ thêm một ngày phép được duyệt sau khi tính: phải tính lại, tiền phép giảm một ngày
    admin_db.execute("""INSERT INTO hr.leave_requests(employee_id,leave_type,start_date,end_date,working_days,status) SELECT id,'annual','2026-12-01','2026-12-01',1,'approved'
                        FROM hr.employees WHERE code=%s""", (NVKD,))
    assert "thay đổi" in err(await cnb("settlement_submit", **a))
    assert (await cnb("settlement_calculate", **a))["leave_days"] == 10
    await cnb("settlement_submit", **a)
    assert "đã trình" in err(await cnb("settlement_calculate", **a))
    assert "không đổi được ngày nghỉ" in str(pytest.raises(psycopg.Error, leave_on, admin_db, NVKD, "2026-12-07").value)
    assert "Chưa đúng bước" in err(await ceo("settlement_approve", decision="approve", **a))
    assert "lý do" in err(await hrd("settlement_review", decision="return", **a))
    await hrd("settlement_review", decision="return", note="kiểm tra lại phép", **a)
    r = await flow(as_, NVKD)
    assert r["status"] == "approved"
    assert "pay_to" not in await hrd("settlement_get", **a) and (await cnb("settlement_get", **a))["pay_to"]["bank_account"]
    today = (await cnb("whoami")).get("today") or str(admin_db.execute("SELECT (now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date").fetchone()[0])
    assert "Ngày trả" in err(await cnb("settlement_mark_paid", paid_on="2026-12-01", **a))
    assert (await cnb("settlement_mark_paid", paid_on=today, **a))["status"] == "paid"
    for u in ("nvkd2", "truongkd", "hrkd", "quyen1"):
        err(await as_(u)("settlement_get", **a))


async def test_no_double_pay(as_, admin_db):
    """Bảng lương tháng đã trình có người này: quyết toán chỉ còn tiền phép."""
    cnb = as_("cnb")
    await cnb("payroll_calculate", **DEC)
    await cnb("payroll_submit", **DEC)
    admin_db.execute("ALTER TABLE hr.employees DISABLE TRIGGER payroll_lock")
    leave_on(admin_db, NVIT, "2026-12-04")
    admin_db.execute("ALTER TABLE hr.employees ENABLE TRIGGER payroll_lock")
    r = await cnb("settlement_calculate", employee_code=NVIT)
    assert r["wages"] is None and r["net_total"] == r["leave_pay"] > 0 and "đã nằm trong bảng lương" in r["warnings"][0]
    await as_("giamdoc")("payroll_review", decision="return", note="sửa", **DEC)
    # Bảng lương mở lại: người này rời bảng lương tháng, quyết toán phải tính lại để có phần lương
    assert "thay đổi" in err(await cnb("settlement_submit", employee_code=NVIT))
    assert (await cnb("settlement_calculate", employee_code=NVIT))["wages"]["paid_days"] == 12
    await cnb("payroll_calculate", **DEC)
    assert (await cnb("payroll_lines", employee_code=NVIT, **DEC))["total"] == 0


async def test_blockers_and_warning(as_, admin_db):
    cnb = as_("cnb")
    leave_on(admin_db, NVKD2, "2026-12-04")
    await cnb("payroll_calculate", **DEC)
    assert "quyết toán riêng" in str((await line(cnb, NVKD2, DEC))["warnings"])
    admin_db.execute("""INSERT INTO hr.leave_requests(employee_id,leave_type,start_date,end_date,working_days) SELECT id,'annual','2026-12-02','2026-12-02',1
                        FROM hr.employees WHERE code=%s""", (NVKD2,))
    assert "chờ duyệt" in str((await cnb("settlement_calculate", employee_code=NVKD2))["blockers"])
    assert "Còn lỗi" in err(await cnb("settlement_submit", employee_code=NVKD2))


async def test_db_guards(env):
    def run(who, q):
        with psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (f"demo-{who}",))
            return c.execute(q).fetchall()
    emp = f"(SELECT id FROM hr.employees WHERE code='{NVKD}')"
    for who, q in [("cnb", "UPDATE hr.final_settlements SET net_total=1 RETURNING 1"), ("cnb", f"SELECT hr.settlement_compute({emp})"),
                   ("cnb", f"SELECT * FROM hr.final_leave({emp}, '2026-12-04')"), ("cnb", "SELECT * FROM hr.payroll_compute('2026-12-01', '{}')"),
                   ("nvkd2", f"SELECT hr.settlement_calculate({emp})")]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            run(who, q)
    assert run("truongkd", "SELECT count(*) FROM hr.final_settlements") == [(0,)]
