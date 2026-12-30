import time

import psycopg
import pytest

from hrm import cli

# Mã theo thứ tự seed
DIR, TKD, NVKD, NVKD2, NVIT, HRKD, CNB = (f"NV{i:05d}" for i in range(1, 8))


def err(r):
    assert hasattr(r, "error"), f"mong đợi lỗi, nhận {r}"
    return r.error


async def approve3(as_, r, note=None):
    """Giám đốc nhân sự review rồi tổng giám đốc duyệt."""
    x = await as_("giamdoc")("change_request_review", request_id=r["request_id"], decision="endorse")
    assert not hasattr(x, "error"), x
    return await as_("tonggd")("change_request_decide", request_id=r["request_id"], decision="approve")


async def codes(user):
    return {e["code"] for e in (await user("employee_search", limit=100))["employees"]}


# ---------- Quyền truy cập ----------
async def test_token_rejected(env, as_):
    now = int(time.time())
    good = cli.dev_token(env.cfg, "demo-nvkd", d=env.keys)
    bad = {
        "expired": cli.dev_token(env.cfg, "demo-nvkd", d=env.keys, exp=now - 10),
        "aud": cli.dev_token(env.cfg, "demo-nvkd", d=env.keys, aud="http://other"),
        "iss": cli.dev_token(env.cfg, "demo-nvkd", d=env.keys, iss="http://evil"),
        "sig": good[:-10] + "AAAAAAAAAA", "junk": "abc"}
    for name, tok in bad.items():
        async with as_("x").http(tok) as h:
            r = await h.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code == 401, name
        assert "resource_metadata=" in r.headers["www-authenticate"]


async def test_discovery_metadata(as_):
    async with as_("x").http() as h:
        r = await h.get("/.well-known/oauth-protected-resource/mcp")
    assert r.json()["resource"] == "http://testserver/mcp"
    assert r.json()["authorization_servers"] == ["http://idp.test"]


async def test_unprovisioned_user(as_):
    u = as_("nguoila")
    assert set(await u.tools()) == {"whoami"}
    assert "demo-nguoila" in err(await u("whoami"))
    assert "chưa được cấp quyền" in err(await u("employee_search"))


async def test_lock_takes_effect_immediately(as_):
    assert (await as_("quyen1")("access_user_status_set", username="nvkd2", status="locked"))["status"] == "locked"
    err(await as_("nvkd2")("employee_search"))
    await as_("quyen1")("access_user_status_set", username="nvkd2", status="active")
    assert await codes(as_("nvkd2"))
    err(await as_("quyen1")("access_user_status_set", username="quyen1", status="active"))


# ---------- Quyền chức năng ----------
async def test_tool_list_by_role(as_):
    emp, acc = await as_("nvkd").tools(), await as_("quyen1").tools()
    assert "leave_request_create" in emp and "employee_create" not in emp and "role_list" not in emp
    assert "role_assign_propose" in acc and "employee_search" not in acc
    assert "s" not in emp["employee_get"].input_schema["properties"]


async def test_hidden_tool_still_denied(as_):
    assert "quyền chức năng" in err(await as_("nvkd")("compensation_change_propose", employee_code=NVKD, base_salary=9e7,
                                                       allowance=0, effective_from="2026-01-01", reason="tự tăng"))


# ---------- Quyền dữ liệu ----------
async def test_row_scope(as_):
    assert await codes(as_("nvkd")) == {NVKD, NVKD2}                 # cùng phòng
    assert await codes(as_("truongkd")) == {TKD, NVKD, NVKD2}        # tuyến quản lý + đơn vị con
    assert await codes(as_("hrkd")) == {TKD, NVKD, NVKD2, HRKD, DIR, CNB}  # KD (được giao) + phòng mình
    assert len(await codes(as_("giamdoc"))) >= 7
    assert "ngoài phạm vi" in err(await as_("nvkd")("employee_get", employee_code=NVIT))


async def test_field_scope(as_):
    every = ["personal", "identity", "contracts", "compensation"]
    me = await as_("nvkd")("employee_get", include=every)
    assert me["code"] == NVKD and me["compensation"][0]["base_salary"] == 22_000_000 and "withheld_no_permission" not in me
    peer = await as_("nvkd")("employee_get", employee_code=NVKD2, include=every)
    assert peer["withheld_no_permission"] == every and "compensation" not in peer
    mgr = await as_("truongkd")("employee_get", employee_code=NVKD, include=["compensation"])
    assert mgr["withheld_no_permission"] == ["compensation"]
    hr = await as_("hrkd")("employee_get", employee_code=NVKD, include=every)
    assert hr["identity"]["national_id"] and hr["withheld_no_permission"] == ["compensation"]
    cnb = await as_("cnb")("employee_get", employee_code=NVKD, include=every)
    assert cnb["compensation"] and cnb["withheld_no_permission"] == ["personal", "identity"]


async def test_reports_follow_data_scope(as_):
    r = await as_("truongkd")("hr_report", kind="headcount")
    assert {x["unit_code"] for x in r["rows"]} == {"KD", "KD1"}
    # Quản lý chỉ có compensation.read:SELF nên chỉ tính được chính mình
    r = await as_("truongkd")("hr_report", kind="payroll_cost")
    assert [x["employees_with_salary"] for x in r["rows"]] == [1]
    assert sum(x["employees_with_salary"] for x in (await as_("cnb")("hr_report", kind="payroll_cost"))["rows"]) >= 7


def test_scope_functions_agree(admin_db):
    n, granted, bad = admin_db.execute(
        """SELECT count(*), count(*) FILTER (WHERE one), count(*) FILTER (WHERE one IS DISTINCT FROM (e IN (SELECT hr.employees_in_scope(u, p))))
           FROM (SELECT u.id u, p.code p, e.id e, hr.employee_in_scope(u.id, p.code, e.id) one
                 FROM hr.users u, hr.permissions p, hr.employees e WHERE p.employee_scoped) x""").fetchone()
    assert n > 1000 and 0 < granted < n and bad == 0


async def test_rls_blocks_raw_sql(env):
    """Giả định lớp nghiệp vụ bị lỗi hoàn toàn: SQL tuỳ ý vẫn không vượt được."""
    denied = psycopg.errors.InsufficientPrivilege
    with psycopg.connect(env.app_url) as c:
        for t in ("employees", "compensation", "employee_identity", "users", "audit_log", "change_requests"):
            assert c.execute(f"SELECT count(*) FROM hr.{t}").fetchone()[0] == 0, t  # chưa có phiên
    def run(who, q, *a):
        with psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (f"demo-{who}",))
            cur = c.execute(q, a)
            return cur.fetchall() if cur.description else cur.rowcount
    assert len(run("nvkd", "SELECT * FROM hr.compensation")) == 1
    assert run("nvkd", "UPDATE hr.employees SET job_title='CEO'") == 0
    for who, q in [
        ("cnb", f"INSERT INTO hr.compensation(employee_id,base_salary,effective_from,change_request_id) SELECT id,1,'2030-01-01',1 FROM hr.employees WHERE code='{NVKD}'"),
        ("giamdoc", "INSERT INTO hr.compensation(employee_id,base_salary,effective_from,change_request_id) VALUES (hr.my_employee_id(),1,'2030-01-01',1)"),
        ("nvkd", "INSERT INTO hr.user_roles(user_id,role_code) VALUES (hr.me(),'HR_DIRECTOR')"),
        ("quyen2", "INSERT INTO hr.user_roles(user_id,role_code) VALUES (hr.me(),'HR_DIRECTOR')"),
        ("hrkd", f"UPDATE hr.employees SET manager_id=hr.my_employee_id() WHERE code='{NVKD}'"),
        ("nvkd", "DELETE FROM hr.audit_log"), ("nvkd", "UPDATE hr.audit_log SET tool='x'"),
        ("nvkd", "INSERT INTO hr.audit_log(user_id,tool,args,outcome) VALUES (gen_random_uuid(),'x','{}','ok')"),
        ("nvkd", "SELECT hr.employees_in_scope(hr.me(),'employee.read')"),
        ("quyen1", "UPDATE hr.users SET employee_id=NULL")]:
        with pytest.raises(denied):
            run(who, q)


# ---------- Hai người duyệt ----------
async def test_salary_change_needs_second_person(as_):
    a = dict(employee_code=NVKD, base_salary=30_000_000, allowance=2_000_000, effective_from="2026-01-01", reason="Tăng lương định kỳ")
    rid = (await as_("cnb")("compensation_change_propose", **a))["request_id"]
    assert len((await as_("nvkd")("employee_get", include=["compensation"]))["compensation"]) == 1  # chưa hiệu lực
    err(await as_("cnb")("change_request_decide", request_id=rid, decision="approve"))
    assert "phạm vi" in err(await as_("nvkd")("change_request_get", request_id=rid))  # nhân viên không thấy đề nghị
    ceo, hrd = as_("tonggd"), as_("giamdoc")
    assert "review" in err(await ceo("change_request_decide", request_id=rid, decision="approve"))     # chưa review
    assert "change_request_review" in err(await hrd("change_request_decide", request_id=rid, decision="approve"))
    d = await hrd("change_request_get", request_id=rid)
    assert d["you_can_review"] and not d["you_can_decide"] and d["waiting_for"] == "review" and d["proposed"]["base_salary"] == "30000000" and d["current"]["base_salary"] == 22_000_000
    await hrd("change_request_review", request_id=rid, decision="endorse")
    assert "đã được review" in err(await hrd("change_request_review", request_id=rid, decision="endorse"))
    d = await ceo("change_request_get", request_id=rid)
    assert d["you_can_decide"] and d["current"]["base_salary"] == 22_000_000 and d["reviewed_by"].startswith("giamdoc")
    assert (await ceo("change_request_decide", request_id=rid, decision="approve"))["status"] == "approved"
    assert (await as_("nvkd")("employee_get", include=["compensation"]))["compensation"][0]["base_salary"] == 30_000_000
    assert "đã được xử lý" in err(await as_("tonggd")("change_request_decide", request_id=rid, decision="approve"))


async def test_cannot_approve_change_about_self(as_):
    rid = (await as_("cnb")("compensation_change_propose", employee_code=DIR, base_salary=1, allowance=0,
                            effective_from="2026-01-01", reason="thử"))["request_id"]
    # Giám đốc nhân sự không đọc, review hay duyệt được đề nghị về mình; không còn ai review nên trình thẳng tổng giám đốc
    for tool, d in (("change_request_get", {}), ("change_request_review", {"decision": "endorse"}), ("change_request_decide", {"decision": "approve"})):
        assert "phạm vi" in err(await as_("giamdoc")(tool, request_id=rid, **d))
    assert (await as_("tonggd")("change_request_get", request_id=rid))["you_can_decide"]
    assert (await as_("tonggd")("change_request_decide", request_id=rid, decision="reject", note="thử"))["status"] == "rejected"


async def test_failed_apply_rolls_back_decision(as_):
    a = dict(employee_code=NVIT, base_salary=5, allowance=0, effective_from="2024-01-15", reason="trùng ngày hiệu lực")
    rid = (await as_("cnb")("compensation_change_propose", **a))["request_id"]
    assert "trùng" in err(await approve3(as_, {"request_id": rid}))
    assert (await as_("cnb")("change_request_get", request_id=rid))["status"] == "pending"
    assert (await as_("cnb")("change_request_cancel", request_id=rid))["status"] == "cancelled"


async def test_self_service_bank_change(as_):
    rid = (await as_("nvkd")("employee_identity_propose", employee_code=NVKD, bank_account="999", reason="đổi ngân hàng"))["request_id"]
    err(await as_("nvkd")("employee_identity_propose", employee_code=NVKD2, bank_account="999", reason="chiếm lương"))
    await as_("giamdoc")("change_request_decide", request_id=rid, decision="approve")
    assert (await as_("nvkd")("employee_get", include=["identity"]))["identity"]["bank_account"] == "999"


async def test_onboard_grant_transfer_terminate(as_):
    hr, boss, adm, apr = as_("hrkd"), as_("giamdoc"), as_("quyen1"), as_("quyen2")
    err(await hr("employee_create", full_name="X", job_title="Y", unit_code="CNTT", hire_date="2026-01-01"))  # ngoài phạm vi
    code = (await hr("employee_create", full_name="Mai Mới", job_title="Tập sự", unit_code="KD1", hire_date="2026-01-01",
                     manager_code=TKD, phone="0911"))["code"]
    assert (await hr("contract_add", employee_code=code, contract_no="HD-1", contract_type="indefinite", start_date="2026-01-01"))["employee"] == code
    # Cấp tài khoản: hai người, quản trị quyền không đọc được hồ sơ
    r = await adm("access_user_create_propose", username="mai", external_id="demo-mai", display_name="Mai", employee_code=code, reason="nhân viên mới")
    err(await adm("change_request_decide", request_id=r["request_id"], decision="approve"))
    await apr("change_request_decide", request_id=r["request_id"], decision="approve")
    assert (await as_("mai")("whoami"))["roles"] == ["EMPLOYEE"]
    # Gán vai trò theo đơn vị
    r = await adm("role_assign_propose", username="mai", role_code="HR_STAFF", unit_code="CNTT", reason="kiêm nhiệm")
    await apr("change_request_decide", request_id=r["request_id"], decision="approve")
    assert NVIT in await codes(as_("mai"))
    chk = await adm("access_check", username="mai", permission="compensation.read", employee_code=NVIT)
    assert not chk["allowed"] and chk["granted_by"]
    r = await adm("role_revoke_propose", username="mai", role_code="HR_STAFF", reason="hết kiêm nhiệm")
    await apr("change_request_decide", request_id=r["request_id"], decision="approve")
    assert NVIT not in await codes(as_("mai"))
    # Điều chuyển
    err(await hr("employee_transfer_propose", employee_code=code, unit_code="CNTT", reason="không phải quản lý trực tiếp"))
    r = await as_("truongkd")("employee_transfer_propose", employee_code=code, unit_code="CNTT", reason="phù hợp hơn")
    await approve3(as_, r)
    assert (await boss("employee_get", employee_code=code))["unit_code"] == "CNTT"
    assert NVIT in await codes(as_("mai")) and NVKD not in await codes(as_("mai"))  # phạm vi đi theo đơn vị mới
    r = await as_("truongkd")("employee_transfer_propose", employee_code=code, unit_code="KD1", reason="quay lại")
    await approve3(as_, r)
    # Nghỉ việc: mất truy cập
    r = await hr("employee_termination_propose", employee_code=code, last_day="2026-02-01", reason="thôi việc")
    err(await boss("change_request_decide", request_id=r["request_id"], decision="approve"))
    await approve3(as_, r)
    err(await as_("mai")("employee_search"))


async def test_role_definition(as_):
    adm, apr = as_("quyen1"), as_("quyen2")
    err(await adm("role_save_propose", role_code="X", name="X", grants=[{"permission": "audit.read", "scope": "SELF"}], reason="sai phạm vi"))
    # Sửa chính vai trò đang cấp quyền duyệt cho người duyệt
    g = [{"permission": p, "scope": "COMPANY"} for p in ("org.read", "access.read", "access.approve", "audit.read")]
    r = await adm("role_save_propose", role_code="ACCESS_APPROVER", name="Duyệt quyền", grants=g, reason="thêm nhật ký")
    assert "audit.read:COMPANY" in r["summary"]
    await apr("change_request_decide", request_id=r["request_id"], decision="approve")
    assert "audit_search" in await apr.tools()


async def test_org_move(as_):
    await as_("giamdoc")("org_unit_save", code="KD9", name="Phòng 9", parent_code="KD")
    assert "bên trong" in err(await as_("hrkd")("org_unit_move_propose", unit_code="KD", new_parent_code="KD9", reason="vòng lặp"))
    r = await as_("hrkd")("org_unit_move_propose", unit_code="KD9", new_parent_code="CNTT", reason="tái cơ cấu")
    await as_("giamdoc")("change_request_decide", request_id=r["request_id"], decision="approve")
    units = {u["code"]: u["parent_code"] for u in (await as_("nvkd")("org_unit_list"))["units"]}
    assert units["KD9"] == "CNTT"


# ---------- Nghỉ phép ----------
async def test_leave_flow(as_):
    emp, mgr = as_("nvkd"), as_("truongkd")
    err(await as_("hrkd")("holiday_set", day="2027-09-02", name="Quốc khánh"))  # không có phạm vi COMPANY
    await as_("giamdoc")("holiday_set", day="2027-09-02", name="Quốc khánh")
    # T4 01/09 -> T2 06/09: trừ lễ 02/09, T7, CN = 3 ngày
    r = await emp("leave_request_create", leave_type="annual", start_date="2027-09-01", end_date="2027-09-06")
    assert r["working_days"] == 3 and r["remaining_after"] == 10  # 12 + 1 vì đủ 3 năm (vào 01/2024)
    assert "Trùng" in err(await emp("leave_request_create", leave_type="sick", start_date="2027-09-06", end_date="2027-09-07"))
    assert "Vượt quỹ" in err(await emp("leave_request_create", leave_type="annual", start_date="2027-10-01", end_date="2027-10-31"))
    err(await emp("leave_request_create", leave_type="sick", start_date="2027-11-01", end_date="2027-11-01", employee_code=NVKD2))
    err(await emp("leave_request_decide", leave_id=r["leave_id"], decision="approve"))
    err(await as_("hrkd")("leave_request_decide", leave_id=r["leave_id"], decision="approve"))
    assert (await mgr("leave_request_decide", leave_id=r["leave_id"], decision="approve"))["status"] == "approved"
    annual = next(b for b in (await emp("leave_balance", year=2027))["balances"] if b["leave_type"] == "annual")
    assert (annual["used_approved"], annual["remaining"]) == (3, 10)
    own = await mgr("leave_request_create", leave_type="annual", start_date="2027-09-07", end_date="2027-09-07")
    assert "chính mình" in err(await mgr("leave_request_decide", leave_id=own["leave_id"], decision="approve"))
    assert (await mgr("leave_request_cancel", leave_id=own["leave_id"]))["status"] == "cancelled"


async def test_update_fields(as_):
    assert (await as_("nvkd")("employee_update", employee_code=NVKD, phone="0988"))["updated_fields"] == ["phone"]
    err(await as_("nvkd")("employee_update", employee_code=NVKD, full_name="Giám đốc"))
    err(await as_("nvkd")("employee_update", employee_code=NVKD2, phone="0988"))
    assert (await as_("hrkd")("employee_update", employee_code=NVKD, work_email="ban@example.com"))["updated_fields"] == ["work_email"]


# ---------- Nhật ký ----------
async def test_audit(as_, admin_db):
    await as_("cnb")("compensation_change_propose", employee_code=NVKD2, base_salary=77_777_777, allowance=0,
                     effective_from="2026-06-01", reason="bí mật")
    await as_("nvkd")("employee_get", employee_code=NVIT)
    e = await as_("kiemtoan")("audit_search", username="cnb", tool="compensation_change_propose", limit=1)
    assert e["entries"][0]["args"]["base_salary"] == "***" and e["entries"][0]["args"]["employee_code"] == NVKD2
    e = await as_("kiemtoan")("audit_search", username="nvkd", outcome="denied", limit=1)
    assert e["entries"][0]["args"]["employee_code"] == NVIT
    err(await as_("nvkd")("audit_search"))
    assert admin_db.execute("SELECT count(*) FROM hr.audit_log WHERE outcome='error'").fetchone()[0] == 0
    assert admin_db.execute("SELECT count(*) FROM hr.audit_log WHERE args::text LIKE '%%77777777%%'").fetchone()[0] == 0


async def test_annual_leave_seniority(as_):
    async def days(year):
        return next(b["entitled"] for b in (await as_("nvkd")("leave_balance", year=year))["balances"] if b["leave_type"] == "annual")
    # Vào làm 01/2024: cứ 3 năm thêm 1 ngày
    assert [await days(y) for y in (2025, 2026, 2027, 2029, 2030, 2033)] == [12, 12, 13, 13, 14, 15]


async def test_duplicate_role_and_clean_error(as_):
    msg = err(await as_("quyen1")("role_assign_propose", username="nvkd", role_code="EMPLOYEE", reason="gán trùng"))
    assert msg.startswith("nvkd đã có vai trò EMPLOYEE")
