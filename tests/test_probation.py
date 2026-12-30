import itertools

import psycopg
import pytest

from test_hrm import DIR, TKD, err

SEQ = itertools.count()
EVAL = dict(recommendation="pass", internal_comment="Nội bộ: cần kèm thêm", employee_feedback="Bạn làm tốt")


async def hire(as_, admin_db, manager=TKD):
    """Tạo nhân viên có tài khoản và mở thử việc. Trả về (mã, người dùng)."""
    name = f"tv{next(SEQ)}"
    code = (await as_("hrkd")("employee_create", full_name="Thử Việc", job_title="Tập sự", unit_code="KD1",
                              hire_date="2026-07-01", manager_code=TKD))["code"]
    admin_db.execute("UPDATE hr.employees SET manager_id=(SELECT id FROM hr.employees WHERE code=%s) WHERE code=%s", (manager, code))
    admin_db.execute("INSERT INTO hr.users(username,external_id,display_name,employee_id) SELECT %s,%s,'TV',id FROM hr.employees WHERE code=%s",
                     (name, f"demo-{name}", code))
    admin_db.execute("INSERT INTO hr.user_roles(user_id,role_code) SELECT id,'EMPLOYEE' FROM hr.users WHERE username=%s", (name,))
    r = await as_("hrkd")("probation_start", employee_code=code)
    assert r["status"] == "in_progress", r
    return code, as_(name)


async def test_max_two_months(as_, admin_db):
    code, _ = await hire(as_, admin_db)
    p = await as_("hrkd")("probation_get", employee_code=code)
    assert (p["start_date"], p["end_date"]) == ("2026-07-01", "2026-08-31")
    assert "chưa kết thúc" in err(await as_("hrkd")("probation_start", employee_code=code))
    await as_("hrkd")("probation_cancel", employee_code=code, reason="mở nhầm")
    assert "2026-08-31" in err(await as_("hrkd")("probation_start", employee_code=code, end_date="2026-09-01"))
    assert (await as_("hrkd")("probation_start", employee_code=code, end_date="2026-07-31"))["end_date"] == "2026-07-31"
    # Hợp đồng thử việc cùng giới hạn; cuối tháng ngắn
    c = dict(employee_code=code, contract_type="probation", start_date="2026-12-31")
    assert "max_2_months" in err(await as_("hrkd")("contract_add", contract_no="TV-1", end_date="2027-02-28", **c))
    assert (await as_("hrkd")("contract_add", contract_no="TV-1", end_date="2027-02-27", **c))["result"] == "created"


async def test_three_steps_pass(as_, admin_db):
    code, me = await hire(as_, admin_db)
    mgr, hrd, ceo = as_("truongkd"), as_("giamdoc"), as_("tonggd")
    await mgr("probation_goals_set", employee_code=code, goals=["Đạt 5 khách hàng", "Nắm quy trình"])
    assert (await me("probation_get"))["goals"] == ["Đạt 5 khách hàng", "Nắm quy trình"]
    results = [{"goal": "Đạt 5 khách hàng", "result": "met"}, {"goal": "Nắm quy trình", "result": "partly_met"}]
    acts = lambda r: [a["action"].split(": ")[1] for a in r["probation_actions"] if a["employee"].startswith(code)]

    # Không nhảy bước
    assert "Chưa đúng bước" in err(await hrd("probation_evaluation_review", employee_code=code, decision="endorse", note="đồng ý"))
    assert "Chưa đúng bước" in err(await ceo("probation_evaluation_approve", employee_code=code, decision="approve"))
    assert "nguyên văn" in err(await mgr("probation_evaluation_submit", employee_code=code, **EVAL, goal_results=results[:1]))
    # Bước 1
    assert acts(await mgr("my_task_list")) == ["probation_evaluation_submit"]
    assert (await mgr("probation_evaluation_submit", employee_code=code, **EVAL, goal_results=results))["status"] == "submitted"
    err(await mgr("probation_goals_set", employee_code=code, goals=["khác"]))
    assert "Chưa đúng bước" in err(await ceo("probation_evaluation_approve", employee_code=code, decision="approve"))
    # Bước 2: đúng người
    err(await mgr("probation_evaluation_review", employee_code=code, decision="endorse", note="tự review"))
    err(await ceo("probation_evaluation_review", employee_code=code, decision="endorse", note="review thay"))
    assert acts(await hrd("my_task_list")) == ["probation_evaluation_review"] and acts(await ceo("my_task_list")) == []
    assert (await hrd("probation_evaluation_review", employee_code=code, decision="endorse", note="Nhất trí"))["status"] == "reviewed"
    # Bước 3
    err(await hrd("probation_evaluation_approve", employee_code=code, decision="approve"))
    assert acts(await ceo("my_task_list")) == ["probation_evaluation_approve"]
    seen = await ceo("probation_get", employee_code=code)
    assert seen["evaluations_newest_first"][0]["review_note"] == "Nhất trí" and seen["you_can_act"]
    # Nhân viên chưa thấy gì trước khi phê duyệt, và không bao giờ thấy nhận xét nội bộ
    before = await me("probation_get")
    assert before["feedback"] is None and "evaluations_newest_first" not in before
    assert (await ceo("probation_evaluation_approve", employee_code=code, decision="approve"))["status"] == "passed"
    after = await me("probation_get")
    assert after["feedback"] == "Bạn làm tốt" and "Nội bộ" not in str(after)
    # Việc tiếp theo
    follow = lambda r: [x["follow_up"] for x in r["probations"] if x["employee"].startswith(code)]
    assert "contract_add" in follow(await as_("hrkd")("probation_list", view="follow_up"))[0]
    await as_("hrkd")("contract_add", employee_code=code, contract_no="CT-1", contract_type="indefinite", start_date="2026-09-01")
    assert follow(await as_("hrkd")("probation_list", view="follow_up")) == []


async def test_return_and_fail(as_, admin_db):
    code, me = await hire(as_, admin_db)
    mgr, hrd, ceo = as_("truongkd"), as_("giamdoc"), as_("tonggd")
    a = dict(employee_code=code)
    await mgr("probation_evaluation_submit", **a, **EVAL)
    assert (await hrd("probation_evaluation_review", **a, decision="return", note="thiếu dẫn chứng"))["status"] == "in_progress"
    await mgr("probation_evaluation_submit", **a, **EVAL)
    await hrd("probation_evaluation_review", **a, decision="endorse", note="được")
    assert "lý do" in err(await ceo("probation_evaluation_approve", **a, decision="return"))
    assert (await ceo("probation_evaluation_approve", **a, decision="return", note="xem lại"))["status"] == "in_progress"
    await mgr("probation_evaluation_submit", **a, **(EVAL | {"recommendation": "fail"}))
    await hrd("probation_evaluation_review", **a, decision="endorse", note="đồng ý")
    r = await ceo("probation_evaluation_approve", **a, decision="approve")
    assert r["status"] == "failed" and "employee_termination_propose" in r["next_step"]
    assert len((await hrd("probation_get", **a))["evaluations_newest_first"]) == 3
    assert (await hrd("employee_get", **a))["termination_date"] is None


async def test_only_direct_manager_submits(as_, admin_db):
    code, me = await hire(as_, admin_db)
    # giamdoc và tonggd là quản lý gián tiếp, có quyền probation.submit theo REPORTS
    for who in ("giamdoc", "tonggd"):
        assert "quản lý trực tiếp" in err(await as_(who)("probation_evaluation_submit", employee_code=code, **EVAL))
    err(await me("probation_evaluation_submit", employee_code=code, **EVAL))
    err(await as_("hrkd")("probation_evaluation_submit", employee_code=code, **EVAL))
    err(await as_("nvkd")("probation_get", employee_code=code))
    err(await as_("cnb")("probation_get", employee_code=code))


async def test_hr_director_own_report(as_, admin_db):
    """Nhân viên do chính giám đốc nhân sự quản lý: vẫn cần tổng giám đốc là người thứ hai."""
    code, _ = await hire(as_, admin_db, manager=DIR)
    hrd = as_("giamdoc")
    assert (await hrd("probation_evaluation_submit", employee_code=code, **EVAL))["status"] == "submitted"
    assert (await hrd("probation_evaluation_review", employee_code=code, decision="endorse", note="đồng ý"))["status"] == "reviewed"
    err(await hrd("probation_evaluation_approve", employee_code=code, decision="approve"))
    assert (await as_("tonggd")("probation_evaluation_approve", employee_code=code, decision="approve"))["status"] == "passed"


async def test_nobody_handles_own_probation(as_):
    assert "của chính mình" in err(await as_("giamdoc")("probation_start", employee_code=DIR))


async def test_db_blocks_shortcuts(env, as_, admin_db):
    code, me = await hire(as_, admin_db)
    def run(who, *qs):
        with psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (f"demo-{who}",))
            for q in qs:
                cur = c.execute(q)
            out = cur.fetchall() if cur.description else cur.rowcount
            c.rollback()
            return out
    emp = f"(SELECT id FROM hr.employees WHERE code='{code}')"
    prob = f"(SELECT max(id) FROM hr.probations WHERE employee_id={emp})"
    ins = f"INSERT INTO hr.probation_evaluations(probation_id,employee_id,recommendation,internal_comment,employee_feedback,submitted_by) VALUES ({prob},{emp},'pass','x','x',hr.me())"
    deny = [("tonggd", f"UPDATE hr.probations SET status='passed' WHERE employee_id={emp}"),
            ("truongkd", f"UPDATE hr.probations SET status='submitted' WHERE employee_id={emp}"),
            ("truongkd", f"UPDATE hr.probations SET end_date='2027-01-01' WHERE employee_id={emp}"),
            ("tonggd", ins), ("hrkd", ins), (me.who, ins)]
    for who, q in deny:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            run(who, q)
    assert run(me.who, f"UPDATE hr.probations SET status='passed' WHERE employee_id={emp}") == 0
    await as_("truongkd")("probation_evaluation_submit", employee_code=code, **EVAL)
    assert run(me.who, "SELECT * FROM hr.probation_evaluations") == []
    ev = f"WHERE probation_id={prob}"
    for who, q in [("tonggd", f"UPDATE hr.probation_evaluations SET approval_decision='approve', approved_by=hr.me() {ev}"),
                   ("giamdoc", f"UPDATE hr.probation_evaluations SET recommendation='fail' {ev}"),
                   ("giamdoc", f"UPDATE hr.probation_evaluations SET review_decision='endorse', reviewed_by=(SELECT submitted_by FROM hr.probation_evaluations {ev}) {ev}")]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            run(who, q)
    with pytest.raises(psycopg.errors.CheckViolation):
        admin_db.execute(f"UPDATE hr.probations SET end_date=start_date + interval '2 months' WHERE id={prob}")
