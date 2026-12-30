"""Tuyến quản lý mẫu: tonggd <- giamdoc <- truongkd, nvit, hrkd, cnb; truongkd <- nvkd, nvkd2."""

import psycopg
import pytest

from test_hrm import CNB, DIR, HRKD, NVIT, NVKD, NVKD2, TKD, err

CEO = "NV00008"
TEAM = {"truongkd": [NVKD, NVKD2], "giamdoc": [TKD, NVIT, HRKD, CNB], "tonggd": [DIR]}
C = "2025-H2"


async def rate(u, code, rating="B", **k):
    return await u("appraisal_rate", employee_code=code, rating=rating, feedback=f"Nhận xét {code}", internal_comment="nội bộ bí mật", **k)


async def test_open_and_self(as_, admin_db):
    hrd = as_("giamdoc")
    err(await as_("truongkd")("appraisal_open", cycle=C))
    assert "tháng cuối" in err(await hrd("appraisal_open", cycle="2098-H1"))
    admin_db.execute("""INSERT INTO hr.employees(code,full_name,job_title,org_unit_id,manager_id,hire_date)
                        SELECT 'TV9','Chưa hợp đồng','x',org_unit_id,manager_id,'2025-12-01' FROM hr.employees WHERE code=%s""", (NVKD,))
    r = await hrd("appraisal_open", cycle=C)
    assert (r["from_date"], r["to_date"], r["participants"]) == ("2025-07-01", "2025-12-31", 7)
    assert {x.split(" ")[0] for x in r["not_included"]} == {CEO, "TV9"} and r["managers_without_permission"] == []
    assert "đã được mở" in err(await hrd("appraisal_open", cycle=C))
    assert "chưa tự đánh giá" in err(await rate(as_("truongkd"), NVKD))
    emp = as_("nvkd")
    assert "Tự đánh giá" in (await emp("my_task_list"))["appraisal_actions"][0]["action"]
    await emp("appraisal_self", rating="A", comment="Vượt doanh số")
    assert (await emp("my_task_list"))["appraisal_actions"] == []
    assert "không thuộc danh sách" in err(await as_("tonggd")("appraisal_self", rating="A", comment="tốt lắm"))
    for u in ("nvkd2", "nvit", "hrkd", "cnb", "truongkd", "giamdoc"):
        await as_(u)("appraisal_self", rating="B", comment="Hoàn thành")


async def test_roll_up(as_):
    emp, mgr, hrd, ceo = as_("nvkd"), as_("truongkd"), as_("giamdoc"), as_("tonggd")
    # Chỉ quản lý trực tiếp; không tự chấm mình
    assert "quản lý trực tiếp" in err(await rate(hrd, NVKD))
    err(await rate(mgr, TKD))
    err(await rate(mgr, NVIT))
    assert "loại C" in err(await rate(mgr, NVKD2, "C", recommendation="raise")).replace("Xếp loại C", "loại C")
    assert (await rate(mgr, NVKD, "A", recommendation="raise_and_grade"))["still_to_rate"] == 1
    assert "không sửa được" in err(await emp("appraisal_self", rating="B", comment="sửa lại"))
    assert NVKD2 in err(await mgr("appraisal_submit"))
    # Cấp trên chưa thấy xếp loại khi nhóm chưa nộp
    seen = {e["employee"][:7]: e for e in (await hrd("appraisal_list", manager_code=TKD))["employees"]}
    assert seen[NVKD]["self_rating"] == "A" and seen[NVKD]["rating"] is None
    await rate(mgr, NVKD2, "C")
    for c in TEAM["giamdoc"]:
        await rate(hrd, c)
    assert TKD in err(await hrd("appraisal_submit"))  # quản lý cấp dưới chưa nộp
    assert (await mgr("appraisal_submit"))["sent_to"].startswith(DIR)
    assert "đã nộp" in err(await rate(mgr, NVKD, "B"))
    seen = {e["employee"][:7]: e for e in (await hrd("appraisal_list", manager_code=TKD))["employees"]}
    assert (seen[NVKD]["rating"], seen[NVKD2]["rating"]) == ("A", "C")
    # Trả lại rồi nộp lại
    await hrd("appraisal_return", manager_code=TKD, note="Xem lại loại C của NVKD2")
    a = (await mgr("my_task_list"))["appraisal_actions"][0]
    assert a["return_note"].startswith("Xem lại")
    await rate(mgr, NVKD2, "B", recommendation="raise")
    await mgr("appraisal_submit")
    await hrd("appraisal_submit")
    assert "Chưa gom đủ" in err(await hrd("appraisal_review"))
    err(await hrd("appraisal_return", manager_code=TKD, note="đã nộp mất rồi"))
    await rate(ceo, DIR, "A", recommendation="raise")
    assert "giám đốc nhân sự" in (await ceo("appraisal_submit"))["sent_to"]


async def test_review_approve_and_privacy(as_):
    emp, mgr, hrd, ceo, cnb = (as_(u) for u in ("nvkd", "truongkd", "giamdoc", "tonggd", "cnb"))
    assert "Review" in (await hrd("my_task_list"))["appraisal_actions"][0]["action"]
    p = await hrd("appraisal_progress")
    assert (p["managers_submitted"], p["managers_total"], p["totals"]["team"], p["totals"]["a"], p["totals"]["b"]) == (3, 3, 7, 1, 5)  # không lộ loại của chính mình
    assert DIR not in str((await hrd("appraisal_list"))["employees"][0]["employee"])
    assert "Chưa đúng bước" in err(await ceo("appraisal_approve"))
    # Giám đốc nhân sự trả nhóm thấp nhất: cả tuyến mở lại và phải nộp lại từ dưới lên
    await hrd("appraisal_return", manager_code=TKD, note="Bổ sung nhận xét")
    assert "Quản lý cấp dưới chưa nộp" in err(await ceo("appraisal_submit"))
    for u in (mgr, hrd, ceo):
        await u("appraisal_submit")
    await hrd("appraisal_review", note="Đồng ý")
    err(await hrd("appraisal_approve"))
    # Trước khi duyệt: nhân viên chưa thấy gì, danh sách đề xuất chưa mở
    mine = (await emp("appraisal_my"))["appraisals"][0]
    assert mine["final_rating"] is None and "bí mật" not in str(mine)
    assert "chưa được" in err(await cnb("appraisal_raise_list"))
    await ceo("appraisal_approve")
    mine = (await emp("appraisal_my"))["appraisals"][0]
    assert (mine["final_rating"], mine["final_feedback"]) == ("A", f"Nhận xét {NVKD}") and "bí mật" not in str(mine)
    err(await emp("appraisal_progress"))
    assert [e["employee"] for e in (await emp("appraisal_list"))["employees"]] == []
    assert "Chưa đúng bước" in err(await rate(mgr, NVKD, "B"))


async def test_basis_for_raise(as_, admin_db):
    cnb, hrd = as_("cnb"), as_("giamdoc")
    r = {x["employee"][:7]: x for x in (await cnb("appraisal_raise_list"))["recommendations"]}
    assert set(r) == {NVKD, NVKD2, DIR} and r[NVKD]["recommendation"] == "tăng lương và tăng bậc"
    assert DIR not in str(await hrd("appraisal_raise_list"))                       # không thấy đề xuất về chính mình
    assert {x["employee"][:7] for x in (await as_("truongkd")("appraisal_raise_list"))["recommendations"]} == {NVKD, NVKD2}
    err(await as_("nvkd")("appraisal_raise_list"))
    # Xếp loại kỳ trước lấy đúng người, đúng kỳ
    admin_db.execute("""INSERT INTO hr.appraisal_cycles SELECT '2025-H1','2025-01-01','2025-06-30',self_due,manager_due,'approved',opened_by,opened_at,
                        reviewed_by,reviewed_at,NULL,approved_by,approved_at,NULL FROM hr.appraisal_cycles WHERE code=%s""", (C,))
    admin_db.execute("""INSERT INTO hr.appraisals SELECT '2025-H1',employee_id,manager_id,NULL,NULL,NULL,'C','x' FROM hr.appraisals WHERE cycle=%s
                        AND employee_id=(SELECT id FROM hr.employees WHERE code=%s)""", (C, NVKD2))
    admin_db.execute("""INSERT INTO hr.appraisal_ratings SELECT '2025-H1',employee_id,manager_id,'C','x',NULL,'none',rated_by,rated_at FROM hr.appraisal_ratings
                        WHERE cycle=%s AND employee_id=(SELECT id FROM hr.employees WHERE code=%s)""", (C, NVKD2))
    r = {x["employee"][:7]: x["previous_rating"] for x in (await cnb("appraisal_raise_list"))["recommendations"]}
    assert r == {NVKD: None, NVKD2: "C", DIR: None}
    q = await cnb("compensation_change_propose", employee_code=NVKD, base_salary=25_000_000, allowance=1_000_000, effective_from="2027-06-01", reason="Loại A")
    assert q["recent_appraisals"] == [{"cycle": C, "rating": "A", "recommendation": "tăng lương và tăng bậc"}]
    seen = await hrd("change_request_get", request_id=q["request_id"])
    assert seen["current"]["recent_appraisals"][0]["rating"] == "A" and seen["current"]["base_salary"] == 22_000_000
    assert "recent_appraisals" in seen["current"]


async def test_roster_changes(as_, admin_db):
    hrd, mgr = as_("giamdoc"), as_("truongkd")
    await hrd("appraisal_open", cycle="2026-H1")
    admin_db.execute("UPDATE hr.appraisal_cycles SET self_due=current_date-1 WHERE code='2026-H1'")  # quá hạn: xếp loại được dù chưa tự đánh giá
    k = dict(cycle="2026-H1")
    for c in TEAM["truongkd"]:
        await rate(mgr, c, **k)
    await mgr("appraisal_submit", **k)
    for c in TEAM["giamdoc"]:
        await rate(hrd, c, **k)
    # Thêm người mới vào nhóm đã nộp, và chuyển NVIT sang truongkd: kết quả cũ của NVIT do quản lý cũ chấm không còn dùng
    admin_db.execute("""INSERT INTO hr.contracts(contract_no,employee_id,contract_type,start_date,created_by)
                        SELECT 'HD-TV9',id,'indefinite','2026-02-01',gen_random_uuid() FROM hr.employees WHERE code='TV9'""")
    admin_db.execute("UPDATE hr.employees SET manager_id=(SELECT id FROM hr.employees WHERE code=%s) WHERE code=%s", (TKD, NVIT))
    r = await hrd("appraisal_roster_sync", **k)
    assert r["participants"] == 8
    a = (await mgr("my_task_list"))["appraisal_actions"]
    a = next(x for x in a if "still_to_rate" in x)
    assert a["still_to_rate"] == 2 and "thay đổi" in a["return_note"]
    assert TKD in err(await hrd("appraisal_submit", **k))
    err(await rate(hrd, NVIT, **k))
    await rate(mgr, NVIT, **k)
    # Người nghỉ việc chưa được xếp loại thì không chặn việc nộp
    admin_db.execute("UPDATE hr.employees SET termination_date=current_date-1 WHERE code='TV9'")
    assert (await mgr("appraisal_submit", **k))["status"] == "submitted"
    # Quản lý mất quyền thì được cảnh báo
    admin_db.execute("DELETE FROM hr.user_roles WHERE role_code='CEO' OR (role_code='MANAGER' AND user_id=(SELECT id FROM hr.users WHERE username='tonggd'))")
    assert [m[:7] for m in (await hrd("appraisal_roster_sync", **k))["managers_without_permission"]] == [CEO]


async def test_db_is_read_only(env):
    for who, q in [
        ("truongkd", "UPDATE hr.appraisal_ratings SET rating='A'"), ("nvkd", "UPDATE hr.appraisals SET final_rating='A'"),
        ("giamdoc", "UPDATE hr.appraisal_cycles SET status='approved'"), ("truongkd", "SELECT hr.appraisal_review('2026-H1',NULL)"),
        ("nvkd", "SELECT hr.appraisal_sync('2026-H1')"), ("nvkd", "SELECT * FROM hr.appraisal_lock('2026-H1','open')")]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (f"demo-{who}",))
            c.execute(q)
    with psycopg.connect(env.app_url) as c:
        c.execute("SELECT * FROM hr.begin_session('demo-nvkd')")
        assert c.execute("SELECT count(*) FROM hr.appraisal_ratings").fetchone()[0] == 0
        assert c.execute("SELECT count(DISTINCT employee_id) FROM hr.appraisals").fetchone()[0] == 1
