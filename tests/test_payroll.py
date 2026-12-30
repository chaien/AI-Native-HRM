"""Kỳ tháng 11/2026: 19/10 - 18/11, 23 ngày công chuẩn. Kỳ tháng 12/2026: 19/11 - 18/12, 22 ngày."""

import psycopg
import pytest

from hrm.domain import attendance as attendance_rules
from test_hrm import NVIT, NVKD, NVKD2, TKD, approve3, err

RUN = "00000000-0000-0000-0000-0000000000bb"
NOV, DEC = dict(year=2026, month=11), dict(year=2026, month=12)


@pytest.fixture(scope="module", autouse=True)
def attendance(env):
    """Mọi người đi làm đủ công; từng test tự xoá hoặc thêm ngoại lệ."""
    from conftest import ADMIN
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SET timezone='Asia/Ho_Chi_Minh'")
        c.execute("INSERT INTO hr.etl_runs VALUES (%s,'test','2026-10-01','2026-12-18',0,0,0,0,'{}',gen_random_uuid(),'2026-12-19')", (RUN,))
        c.execute("""INSERT INTO hr.attendance_punches(source,source_ref,employee_id,punched_at,run_id)
          SELECT 'test', e.code||d::date||t, e.id, d::date + t::time, %s FROM hr.employees e,
            generate_series('2026-10-01'::timestamp,'2026-12-18','1 day') d, unnest(ARRAY['07:55','17:05']) t WHERE extract(isodow FROM d) < 6""", (RUN,))


def miss(db, code, *days):
    db.execute("SET timezone='Asia/Ho_Chi_Minh'")
    db.execute("DELETE FROM hr.attendance_punches WHERE employee_id=(SELECT id FROM hr.employees WHERE code=%s) AND punched_at::date = ANY(%s::date[])", (code, list(days)))


def hire(db, code, hired, salary, contract, start=None, end=None):
    db.execute("""INSERT INTO hr.employees(code,full_name,job_title,org_unit_id,manager_id,hire_date)
                  SELECT %s,%s,'x',org_unit_id,manager_id,%s FROM hr.employees WHERE code=%s""", (code, code, hired, NVKD))
    db.execute("""INSERT INTO hr.compensation(employee_id,base_salary,allowance,effective_from,change_request_id)
                  SELECT id,%s,0,%s,(SELECT min(id) FROM hr.change_requests) FROM hr.employees WHERE code=%s""", (salary, hired, code))
    db.execute("""INSERT INTO hr.contracts(contract_no,employee_id,contract_type,start_date,end_date,created_by)
                  SELECT 'T-'||code,id,%s,%s,%s,gen_random_uuid() FROM hr.employees WHERE code=%s""", (contract, start or hired, end, code))
    db.execute("SET timezone='Asia/Ho_Chi_Minh'")
    db.execute("""INSERT INTO hr.attendance_punches(source,source_ref,employee_id,punched_at,run_id)
          SELECT 'test', e.code||d::date||t, e.id, d::date + t::time, %s FROM hr.employees e,
            generate_series(%s::timestamp,'2026-12-18','1 day') d, unnest(ARRAY['07:55','17:05']) t WHERE extract(isodow FROM d) < 6 AND e.code=%s""", (RUN, hired, code))


async def line(user, code, period):
    return (await user("payroll_lines", employee_code=code, **period))["lines"][0]


def test_progressive_tax(admin_db):
    b = admin_db.execute("SELECT tax_brackets FROM hr.payroll_policies LIMIT 1").fetchone()[0]
    from psycopg.types.json import Jsonb
    for income, tax in [(0, 0), (8_300_000, 415_000), (10_000_000, 500_000), (30_000_000, 2_500_000), (60_000_000, 8_500_000),
                        (100_000_000, 20_500_000), (120_000_000, 27_500_000)]:
        assert admin_db.execute("SELECT hr.progressive_tax(%s,%s)", (income, Jsonb(b))).fetchone()[0] == tax, income


async def test_calculation(as_, admin_db):
    cnb = as_("cnb")
    p = await cnb("payroll_calculate", **NOV)
    assert (p["from_date"], p["to_date"], p["pay_by"], p["status"]) == ("2026-10-19", "2026-11-18", "2026-11-25", "draft")
    assert p["totals"]["employees"] == 8 and p["totals"]["employees_with_blockers"] == 0
    # Đủ công trả đủ tiền. NVKD: 22tr + 1tr phụ cấp; bảo hiểm 10,5%; chịu thuế 23 - 2,415 - 15,5 = 5,085tr x 5%
    r = await line(cnb, NVKD, NOV)
    assert (r["standard_days"], r["paid_days"], r["gross"]) == (23, 23, 23_000_000)
    assert (r["ee_social"], r["ee_health"], r["ee_unemployment"]) == (1_840_000, 345_000, 230_000)
    assert (r["taxable"], r["tax"], r["net"]) == (5_085_000, 254_250, 20_330_750)
    assert r["er_insurance"] == 23_000_000 * 0.215
    # Vắng 1 ngày trừ 1/23; vào 9:00 chưa giải trình trừ nửa công
    miss(admin_db, NVKD2, "2026-10-20", "2026-10-21")
    admin_db.execute("""INSERT INTO hr.attendance_punches(source,source_ref,employee_id,punched_at,run_id) SELECT 'test','late'||t,id,('2026-10-21 '||t||'+07')::timestamptz,%s
                        FROM hr.employees, unnest(ARRAY['09:00','17:00']) t WHERE code=%s""", (RUN, NVKD2))
    await cnb("payroll_calculate", **NOV)
    r = await line(cnb, NVKD2, NOV)
    assert (r["paid_days"], r["gross"], r["late_early_minutes"]) == (21.5, round(23_000_000 * 21.5 / 23) + round(1_000_000 * 21.5 / 23), 60)
    assert (r["half_deducted_days"], r["full_deducted_days"]) == (1, 1)
    assert any("nửa công" in w for w in r["warnings"]) and any("cả công" in w for w in r["warnings"])


async def test_leave_holiday_raise_and_caps(as_, admin_db):
    cnb = as_("cnb")
    async def leave(kind, a, b):
        r = await as_("nvit")("leave_request_create", leave_type=kind, start_date=a, end_date=b)
        await as_("giamdoc")("leave_request_decide", leave_id=r["leave_id"], decision="approve")
    # Phép năm có lương, không lương thì không; ngày lễ có lương
    await leave("annual", "2026-11-02", "2026-11-02")
    await leave("unpaid", "2026-11-03", "2026-11-04")
    miss(admin_db, NVIT, "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05")
    admin_db.execute("INSERT INTO hr.holidays VALUES ('2026-11-05','Lễ thử')")
    await cnb("payroll_calculate", **NOV)
    r = await line(cnb, NVIT, NOV)
    assert (r["standard_days"], r["paid_days"], r["paid_leave_days"], r["holiday_days"]) == (23, 21, 1, 1)
    # Tăng lương giữa kỳ: 19/10-30/10 (10 ngày) mức cũ 21tr, từ 1/11 (13 ngày) mức 120tr. Trần BHXH 50,6tr, BHTN 106,2tr
    q = await cnb("compensation_change_propose", employee_code=TKD, base_salary=120_000_000, allowance=0, effective_from="2026-11-01", reason="thăng chức")
    await approve3(as_, q)
    await cnb("payroll_calculate", **NOV)
    r = await line(cnb, TKD, NOV)
    assert r["base_pay"] == round((21 * 10 + 120 * 13) * 1_000_000 / 23)
    assert (r["ee_social"], r["ee_health"], r["ee_unemployment"]) == (4_048_000, 759_000, 1_062_000)


async def test_probation_new_hire_leaver_and_dependents(as_, admin_db):
    cnb = as_("cnb")
    hire(admin_db, "TV1", "2026-10-19", 20_000_000, "probation", end="2026-12-18")
    hire(admin_db, "MOI1", "2026-11-09", 23_000_000, "indefinite")   # tháng 11: 5 ngày chưa vào làm -> vẫn đóng BHXH
    hire(admin_db, "MOI2", "2026-11-16", 23_000_000, "fixed_term", start="2026-11-23", end="2027-11-22")
    d = await as_("nvkd")("dependent_add_propose", full_name="Phạm Bé", relationship="con", from_month="2026-11", reason="con sinh")
    err(await as_("nvkd")("change_request_decide", request_id=d["request_id"], decision="approve"))
    await cnb("change_request_decide", request_id=d["request_id"], decision="approve")
    err(await as_("nvkd2")("dependent_list", employee_code=NVKD))
    await cnb("payroll_calculate", **NOV)
    r = await line(cnb, "TV1", NOV)  # thử việc: không bảo hiểm, khấu trừ 10%
    assert (r["tax_method"], r["insurance_salary"], r["tax"], r["net"]) == ("flat", 0, 2_000_000, 18_000_000)
    r = await line(cnb, "MOI1", NOV)
    assert (r["paid_days"], r["gross"], r["ee_social"]) == (8, 8_000_000, 1_840_000)
    r = await line(cnb, "MOI2", NOV)  # hợp đồng chưa bắt đầu
    assert r["blockers"] == ["Không có hợp đồng còn hiệu lực"]
    assert "lỗi phải xử lý" in err(await cnb("payroll_submit", **NOV))
    admin_db.execute("UPDATE hr.contracts SET start_date='2026-11-16' WHERE contract_no='T-MOI2'")
    r = await line(cnb, NVKD, NOV)
    assert (r["dependents"], r["taxable"], r["tax"], r["net"]) == (1, 0, 0, 20_585_000)
    # Nghỉ không lương từ 14 ngày trong tháng dương lịch, kể cả phần đã duyệt sau ngày chốt: không đóng
    e = await as_("nvkd2")("leave_request_create", leave_type="unpaid", start_date="2026-11-11", end_date="2026-11-30")
    await as_("truongkd")("leave_request_decide", leave_id=e["leave_id"], decision="approve")
    miss(admin_db, NVKD2, *[f"2026-11-{x}" for x in range(11, 31)])
    await cnb("payroll_calculate", **NOV)
    assert (await line(cnb, NVKD2, NOV))["insurance_salary"] == 0


async def test_three_steps_lock_and_payslip(as_, admin_db, monkeypatch):
    monkeypatch.setattr(attendance_rules, "late_for_deadline", lambda d, today: False)
    cnb, hrd, ceo, emp = as_("cnb"), as_("giamdoc"), as_("tonggd"), as_("nvkd")
    # Ai không có quyền thì không thấy tool, gọi thẳng cũng bị chặn
    for who in ("nvkd", "truongkd", "hrkd"):
        assert not {t for t in await as_(who).tools() if t.startswith("payroll_")} - {"payroll_policy_get"}
        err(await as_(who)("payroll_get", **NOV))
        err(await as_(who)("payroll_lines", **NOV))
    err(await hrd("payroll_calculate", **NOV))
    # Số liệu đổi sau lần tính cuối thì phải xem lại
    miss(admin_db, NVIT, "2026-11-10")
    assert "đã thay đổi" in err(await cnb("payroll_submit", **NOV))
    await cnb("payroll_calculate", **NOV)
    assert "Chưa đúng bước" in err(await hrd("payroll_review", decision="endorse", **NOV))
    assert (await cnb("payroll_submit", **NOV))["status"] == "submitted"
    assert "tính lại" in err(await cnb("payroll_calculate", **NOV))
    # Khoá đầu vào của kỳ
    fix = await as_("nvit")("attendance_explain", work_date="2026-11-10", check_in="08:00", check_out="17:00", reason="quên chấm")
    assert "đã khoá" in err(await hrd("change_request_decide", request_id=fix["request_id"], decision="approve"))
    q = await cnb("compensation_change_propose", employee_code=NVIT, base_salary=1, allowance=0, effective_from="2026-11-18", reason="lùi ngày")
    assert "đã khoá" in err(await approve3(as_, q))
    # Trả lại mở khoá để sửa, rồi trình lại
    assert "lý do" in err(await hrd("payroll_review", decision="return", **NOV))
    await hrd("payroll_review", decision="return", note="bổ sung công NVIT", **NOV)
    await hrd("change_request_decide", request_id=fix["request_id"], decision="approve")
    await cnb("payroll_calculate", **NOV)
    await cnb("payroll_submit", **NOV)
    assert "2026-11" in [a["month"] for a in (await hrd("my_task_list"))["payroll_actions"]]
    err(await ceo("payroll_approve", decision="approve", **NOV))
    await hrd("payroll_review", decision="endorse", **NOV)
    err(await emp("payslip_get", month="2026-11"))            # chưa duyệt thì chưa thấy
    err(await cnb("payroll_payment_list", **NOV))
    err(await hrd("payroll_approve", decision="approve", **NOV))
    assert (await ceo("payroll_approve", decision="approve", **NOV))["status"] == "approved"
    slip = await emp("payslip_get")
    assert slip["employee"].startswith(NVKD) and slip["net"] == 20_585_000
    pay = await cnb("payroll_payment_list", **NOV)
    assert pay["total_amount"] == (await cnb("payroll_get", **NOV))["totals"]["net"]
    assert {x["bank_account"] for x in pay["payments"]} >= {None, "10000002"}
    err(await ceo("payroll_payment_list", **NOV))
    err(await cnb("payroll_mark_paid", paid_on="2026-11-25", **NOV))  # trước ngày duyệt
    today = admin_db.execute("SELECT (now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date").fetchone()[0].isoformat()
    assert (await cnb("payroll_mark_paid", paid_on=today, **NOV))["status"] == "paid"


async def test_blockers_and_future(as_, admin_db):
    cnb = as_("cnb")
    err(await cnb("payroll_calculate", year=2030, month=1))
    assert "tham số" in err(await cnb("payroll_calculate", year=2025, month=6))
    admin_db.execute("UPDATE hr.etl_runs SET to_date='2026-12-15' WHERE id=%s", (RUN,))
    miss(admin_db, NVIT, "2026-12-17")
    await cnb("payroll_calculate", **DEC)
    r = await line(cnb, NVIT, DEC)
    assert "1 ngày chưa đồng bộ chấm công" in r["blockers"] and r["previous_net"] > 0


async def test_policy_change(as_):
    cnb = as_("cnb")
    old = await cnb("payroll_policy_propose", effective_month="2026-11", legal_basis="x", reason="thử", personal_deduction=1)
    assert "muộn hơn" in err(old)
    q = await cnb("payroll_policy_propose", effective_month="2027-07", legal_basis="Nghị định thử", reason="thử nghiệm", reference_salary=2_700_000)
    err(await cnb("change_request_decide", request_id=q["request_id"], decision="approve"))
    await as_("giamdoc")("change_request_decide", request_id=q["request_id"], decision="approve")
    p = (await as_("nvkd")("payroll_policy_get"))["policies"][0]
    assert (p["reference_salary"], p["regional_minimum_wage"], p["effective_from"]) == (2_700_000, 5_700_000, "2027-07-01")


async def test_db_blocks_shortcuts(env, admin_db):
    me = "hr.my_employee_id()"
    for who, q in [
        ("cnb", "UPDATE hr.payroll_lines SET net=net*2"), ("cnb", "DELETE FROM hr.payroll_lines"),
        ("cnb", "UPDATE hr.payroll_periods SET status='approved', approved_by=hr.me() WHERE month='2026-12-01'"),
        ("cnb", "UPDATE hr.payroll_periods SET status='submitted', submitted_by=hr.me() WHERE month='2026-12-01'"),  # còn blockers
        ("tonggd", "UPDATE hr.payroll_periods SET status='draft', returned_by=hr.me() WHERE month='2026-11-01'"),    # đã trả
        ("giamdoc", "SELECT hr.payroll_calculate('2026-12-01')"),
        ("cnb", f"INSERT INTO hr.tax_dependents(employee_id,full_name,relationship,from_month,change_request_id) VALUES ({me},'x','y','2026-11-01',1)"),
        ("cnb", "INSERT INTO hr.payroll_policies(effective_from,reference_salary,regional_minimum_wage,personal_deduction,dependent_deduction,"
                "tax_brackets,flat_tax_threshold,legal_basis) VALUES ('2028-01-01',1,1,1,1,'[]',1,'x')")]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (f"demo-{who}",))
            c.execute(q)
    for who, months in [("nvkd", 1), ("svc-etl", 0)]:
        with psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (who if who == "svc-etl" else f"demo-{who}",))
            assert c.execute("SELECT count(*) FROM hr.payroll_lines").fetchone()[0] == months
            assert c.execute("SELECT count(*) FROM hr.payroll_bank_accounts('2026-11-01')").fetchone()[0] == 0
