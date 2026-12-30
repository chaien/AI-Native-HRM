import psycopg
import pytest

from test_hrm import NVIT, NVKD, TKD, approve3, err


@pytest.fixture
async def newbie(as_, admin_db, request):
    """Nhân viên mới ở KD1 dưới truongkd, có tài khoản và checklist đang chạy."""
    name = "n" + str(abs(hash(request.node.name)) % 10**8)
    code = (await as_("hrkd")("employee_create", full_name="Người Mới", job_title="Tập sự", unit_code="KD1",
                              hire_date="2026-03-02", manager_code=TKD))["code"]
    admin_db.execute("INSERT INTO hr.users(username,external_id,display_name,employee_id) SELECT %s,%s,'Mới',id FROM hr.employees WHERE code=%s",
                     (name, f"demo-{name}", code))
    admin_db.execute("INSERT INTO hr.user_roles(user_id,role_code) SELECT id,'EMPLOYEE' FROM hr.users WHERE username=%s", (name,))
    started = await as_("hrkd")("onboarding_start", employee_code=code)
    return code, as_(name), started


async def mine(user, code):
    return {t["title"]: t["task_id"] for t in (await user("my_task_list", limit=100))["tasks"] if t["employee"].startswith(code)}


async def test_full_flow(as_, newbie):
    code, me, started = newbie
    hr, mgr, it = as_("hrkd"), as_("truongkd"), as_("nvit")
    assert len(started["tasks"]) == 10 and started["tasks"][0]["due_date"] == "2026-02-23"
    assert started["record_readiness"] == {"manager": True, "personal_info": False, "identity_and_bank": False, "contract": False,
                                           "compensation": False, "system_account": True}
    assert "đang trong quá trình" in err(await hr("onboarding_start", employee_code=code))

    by = {"me": await mine(me, code), "mgr": await mine(mgr, code), "it": await mine(it, code), "hr": await mine(hr, code)}
    assert {k: len(v) for k, v in by.items()} == {"me": 3, "mgr": 3, "it": 1, "hr": 3}

    assert "bắt buộc" in err(await hr("onboarding_close", employee_code=code, result="completed"))
    for who, u in (("me", me), ("mgr", mgr), ("it", it), ("hr", hr)):
        for title, tid in by[who].items():
            if title != "Trao đổi sau 30 ngày làm việc":  # việc không bắt buộc
                assert (await u("task_complete", task_id=tid))["status"] == "done"
    row = next(o for o in (await hr("onboarding_list"))["onboardings"] if o["employee"].startswith(code))
    assert (row["done"], row["total"], row["overdue"]) == (9, 10, 1)
    r = await hr("onboarding_close", employee_code=code, result="completed")
    assert "contract" in r["record_still_missing"] and "manager" not in r["record_still_missing"]
    # Đã đóng: việc còn lại biến mất và bị khoá
    assert await mine(mgr, code) == {}
    err(await mgr("task_complete", task_id=by["mgr"]["Trao đổi sau 30 ngày làm việc"]))


async def test_who_can_do_what(as_, newbie):
    code, me, started = newbie
    ids = {t["assignee"]: t["task_id"] for t in started["tasks"]}
    # Nhân viên xem được checklist của mình nhưng không làm thay quản lý, không quản lý checklist
    assert (await me("onboarding_get"))["status"] == "in_progress"
    assert "không giao cho bạn" in err(await me("task_complete", task_id=ids["manager"]))
    err(await me("onboarding_close", employee_code=code, result="cancelled", note="thôi"))
    err(await me("onboarding_task_adjust", task_id=ids["hr"], action="skip", note="bỏ qua"))
    # CNTT chỉ thấy đúng việc của đơn vị mình, không thấy hồ sơ hay phần còn lại
    err(await as_("nvit")("employee_get", employee_code=code))
    err(await as_("nvit")("onboarding_get", employee_code=code))
    err(await as_("nvit")("task_complete", task_id=ids["employee"]))
    # Đồng nghiệp cùng phòng thấy danh bạ nhưng không thấy tiến độ
    err(await as_("nvkd")("onboarding_get", employee_code=code))
    err(await as_("nvkd")("onboarding_start", employee_code=NVKD))
    err(await as_("cnb")("onboarding_get", employee_code=code))
    # Quản lý xem được nhưng không điều chỉnh; HR không thuộc phạm vi thì không bắt đầu được
    assert (await as_("truongkd")("onboarding_get", employee_code=code))["tasks"]
    err(await as_("truongkd")("onboarding_task_adjust", task_id=ids["manager"], action="skip", note="bỏ qua"))
    err(await as_("hrkd")("onboarding_start", employee_code=NVIT))


async def test_adjust_add_cancel(as_, newbie):
    code, me, started = newbie
    hr = as_("hrkd")
    tid = next(t["task_id"] for t in started["tasks"] if t["assignee"] == "employee")
    await me("task_complete", task_id=tid)
    assert (await hr("onboarding_task_adjust", task_id=tid, action="reopen", note="thiếu bản gốc"))["status"] == "pending"
    assert tid in (await mine(me, code)).values()
    assert (await hr("onboarding_task_adjust", task_id=tid, action="skip", note="không cần"))["status"] == "skipped"
    err(await hr("onboarding_task_add", employee_code=code, title="Cấp VPN", assignee="unit", due_date="2026-03-05"))
    await hr("onboarding_task_add", employee_code=code, title="Cấp VPN", assignee="unit", unit_code="CNTT", due_date="2026-03-05")
    assert "Cấp VPN" in await mine(as_("nvit"), code)
    err(await hr("onboarding_close", employee_code=code, result="cancelled"))
    assert "employee_termination_propose" in (await hr("onboarding_close", employee_code=code, result="cancelled", note="không nhận việc"))["next_step"]


async def test_tasks_follow_new_manager(as_, newbie):
    code, _, _ = newbie
    r = await as_("truongkd")("employee_transfer_propose", employee_code=code, manager_code=NVKD, reason="đổi người phụ trách")
    await approve3(as_, r)
    assert await mine(as_("truongkd"), code) == {}
    assert len(await mine(as_("nvkd"), code)) == 3


async def test_template(as_, newbie):
    code, _, _ = newbie
    task = dict(title="Đào tạo sản phẩm", assignee="unit", unit_code="KD", due_offset_days=5)
    err(await as_("hrkd")("onboarding_template_save", template_code="KD", name="Kinh doanh", tasks=[task]))
    err(await as_("giamdoc")("onboarding_template_save", template_code="KD", name="Kinh doanh", tasks=[task | {"assignee": "hr"}]))
    await as_("giamdoc")("onboarding_template_save", template_code="KD", name="Kinh doanh", tasks=[task])
    await as_("hrkd")("onboarding_close", employee_code=code, result="cancelled", note="làm lại theo mẫu khác")
    r = await as_("hrkd")("onboarding_start", employee_code=code, template_code="kd")
    assert [t["title"] for t in r["tasks"]] == ["Đào tạo sản phẩm"] and r["tasks"][0]["due_date"] == "2026-03-07"
    # Sửa mẫu không đổi checklist đang chạy
    await as_("giamdoc")("onboarding_template_save", template_code="KD", name="Kinh doanh", tasks=[task | {"title": "Khác"}])
    assert (await as_("hrkd")("onboarding_get", employee_code=code))["tasks"][0]["title"] == "Đào tạo sản phẩm"


async def test_rls_direct(env, as_, newbie):
    code, me, started = newbie
    ids = {t["assignee"]: t["task_id"] for t in started["tasks"]}
    def run(who, q):
        with psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (f"demo-{who}",))
            cur = c.execute(q)
            return cur.fetchall() if cur.description else cur.rowcount
    assert run("nvkd", f"SELECT * FROM hr.checklist_tasks WHERE id={ids['hr']}") == []
    assert run(me.who, f"UPDATE hr.checklist_tasks SET status='done', done_by=hr.me() WHERE id={ids['manager']}") == 0
    assert run(me.who, "UPDATE hr.checklists SET status='completed', closed_by=hr.me()") == 0
    assert run("nvkd", "SELECT * FROM hr.onboarding_readiness((SELECT id FROM hr.employees WHERE code='%s'))" % code) == []
    for who, q in [(me.who, f"UPDATE hr.checklist_tasks SET status='skipped', note='x', done_by=hr.me() WHERE id={ids['employee']}"),
                   (me.who, f"UPDATE hr.checklist_tasks SET title='x' WHERE id={ids['employee']}"),
                   ("nvit", "UPDATE hr.checklist_tasks SET status='done', done_by=gen_random_uuid() WHERE status='pending'")]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            run(who, q)
