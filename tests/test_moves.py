"""Chặng 6. Tuyến mẫu: tonggd <- giamdoc <- truongkd, nvit, hrkd, cnb; truongkd <- nvkd, nvkd2."""

from datetime import date, timedelta

import psycopg
import pytest

from test_hrm import CNB, DIR, HRKD, NVIT, NVKD, NVKD2, TKD, approve3, err

CEO = "NV00008"
TODAY = date.today()


async def emp(as_, code):
    e = await as_("tonggd")("employee_get", employee_code=code)
    return e["unit_code"], (e["manager"] or "")[:7], e["job_title"]


def ago(db, days):
    db.execute("UPDATE hr.personnel_moves SET effective_from=effective_from-%s, trial_end=trial_end-%s WHERE status IN ('trial','scheduled')", (days, days))


async def test_pay_scale(as_):
    cnb, hrd, ceo = as_("cnb"), as_("giamdoc"), as_("tonggd")
    a = dict(grade="cv", name="Chuyên viên", effective_from="2027-01-01", reason="Ban hành thang lương")
    err(await as_("truongkd")("pay_grade_propose", salaries=[1], **a))
    err(await as_("nvkd")("pay_grade_list"))
    assert "tăng dần" in err(await cnb("pay_grade_propose", salaries=[12_000_000, 11_000_000], **a))
    q = await cnb("pay_grade_propose", salaries=[23_000_000, 25_000_000, 27_500_000], **a)
    assert "CV: 3 bậc" in q["summary"]
    assert "review" in err(await ceo("change_request_decide", request_id=q["request_id"], decision="approve"))
    assert q["request_id"] in [x.get("request_id") for x in (await hrd("my_task_list"))["personnel_actions"]]
    assert (await approve3(as_, q))["status"] == "approved"
    g = (await cnb("pay_grade_list"))["grades"]
    assert g[0]["steps"][2] == {"step": 3, "base_salary": 27_500_000}
    # Tăng bậc: lương lấy theo thang tại ngày hiệu lực
    b = dict(employee_code=NVKD, allowance=3_000_000, reason="Loại A")
    assert "không có hiệu lực" in err(await cnb("compensation_change_propose", grade="CV", step=1, effective_from="2026-12-31", **b))
    assert "3 bậc" in err(await cnb("compensation_change_propose", grade="CV", step=4, effective_from="2027-02-01", **b))
    assert "HOẶC" in err(await cnb("compensation_change_propose", grade="CV", step=1, base_salary=1, effective_from="2027-02-01", **b))
    assert "phụ cấp chức vụ" in err(await cnb("compensation_change_propose", grade="CV", step=2, position_allowance=4_000_000, effective_from="2027-02-01", **b))
    q = await cnb("compensation_change_propose", grade="CV", step=2, position_allowance=2_000_000, effective_from="2027-02-01", **b)
    assert (q["base_salary"], q["current"]["base_salary"]) == (25_000_000, 22_000_000)
    await approve3(as_, q)
    pay = (await as_("nvkd")("employee_get", include=["compensation"]))["compensation"][0]
    assert (pay["base_salary"], pay["grade"], pay["step"], pay["allowance"], pay["position_allowance"]) == (25_000_000, "CV", 2, 3_000_000, 2_000_000)
    # Không nêu phụ cấp chức vụ thì giữ mức đang có
    q = await cnb("compensation_change_propose", grade="CV", step=3, effective_from="2027-08-01", **b)
    assert (await as_("giamdoc")("change_request_get", request_id=q["request_id"]))["proposed"]["position_allowance"] == "2000000.00"
    r = await hrd("change_request_review", request_id=q["request_id"], decision="reject", note="chưa đủ thời gian giữ bậc")
    assert r["status"] == "rejected" and "đã được xử lý" in err(await ceo("change_request_decide", request_id=q["request_id"], decision="approve"))
    # Sửa thang: người đang hưởng không tự đổi; ngừng dùng ngạch
    a["effective_from"] = "2027-06-01"
    await approve3(as_, await cnb("pay_grade_propose", salaries=[], **a))
    assert (await as_("nvkd")("employee_get", include=["compensation"]))["compensation"][0]["base_salary"] == 25_000_000
    assert "không có hiệu lực" in err(await cnb("compensation_change_propose", grade="CV", step=1, effective_from="2027-07-01", **b))


async def test_transfer_with_effective_date(as_, admin_db):
    mgr, hrd, ceo = as_("truongkd"), as_("giamdoc"), as_("tonggd")
    assert "quản lý trực tiếp" in err(await hrd("employee_transfer_propose", employee_code=NVKD2, unit_code="CNTT", reason="quản lý gián tiếp"))
    assert "trước hôm nay" in err(await mgr("employee_transfer_propose", employee_code=NVKD2, unit_code="CNTT", effective_from="2026-01-01", reason="lùi ngày"))
    assert "Không có gì" in err(await mgr("employee_transfer_propose", employee_code=NVKD2, unit_code="KD1", reason="không đổi"))
    # Người nhận nằm ngoài phạm vi của người trình vẫn nêu được
    eff = (TODAY + timedelta(days=10)).isoformat()
    q = await mgr("employee_transfer_propose", employee_code=NVKD2, unit_code="CNTT", manager_code=NVIT, effective_from=eff, reason="cần người bên CNTT")
    r = await approve3(as_, q)
    assert r["move_status"] == "scheduled" and await emp(as_, NVKD2) == ("KD1", TKD, "Chuyên viên kinh doanh")
    assert "chờ tới ngày" in err(await mgr("employee_transfer_propose", employee_code=NVKD2, job_title="Khác", reason="chồng quyết định"))
    assert (await as_("nvkd2")("personnel_move_list"))["moves"][0]["status"] == "scheduled"
    assert (await as_("nvkd")("personnel_move_list"))["moves"] == []
    err(await hrd("personnel_move_cancel", move_id=r["move_id"], note="không phải người duyệt"))
    # Tới ngày thì tự có hiệu lực, ở lần truy cập đầu tiên của bất kỳ ai
    ago(admin_db, 10)
    await as_("kiemtoan")("whoami")
    assert await emp(as_, NVKD2) == ("CNTT", NVIT, "Chuyên viên kinh doanh")
    # Lỗi khi tới ngày: ghi nhận, không chặn người khác đăng nhập
    for u in (hrd, ceo):
        assert not [x for x in (await u("my_task_list"))["personnel_actions"] if "error" in x]
    nvit = as_("nvit")
    err(await nvit("employee_transfer_propose", employee_code=NVKD2, unit_code="KD1", reason="không có vai trò quản lý"))
    q = await hrd("employee_transfer_propose", employee_code=NVIT, manager_code=NVKD2, reason="tạo vòng lặp")
    assert "vòng lặp" in err(await approve3(as_, q))
    assert (await hrd("change_request_get", request_id=q["request_id"]))["status"] == "pending"
    await hrd("change_request_cancel", request_id=q["request_id"])
    q = await hrd("employee_transfer_propose", employee_code=NVIT, manager_code=TKD, effective_from=eff, reason="đổi quản lý")
    await approve3(as_, q)
    admin_db.execute("UPDATE hr.employees SET termination_date=current_date-1 WHERE code=%s", (TKD,))
    ago(admin_db, 10)
    assert (await as_("kiemtoan")("whoami"))["username"] == "kiemtoan"
    assert [x["error"] for x in (await hrd("my_task_list"))["personnel_actions"] if "error" in x] == ["Quản lý mới đã nghỉ việc."]
    admin_db.execute("UPDATE hr.employees SET termination_date=NULL WHERE code=%s", (TKD,))
    # Huỷ trước ngày hiệu lực
    q = await hrd("employee_transfer_propose", employee_code=HRKD, job_title="Chuyên viên chính", effective_from=eff, reason="nâng ngạch")
    r = await approve3(as_, q)
    assert (await ceo("personnel_move_cancel", move_id=r["move_id"], note="hoãn lại"))["status"] == "cancelled"
    admin_db.execute("UPDATE hr.employees SET manager_id=(SELECT id FROM hr.employees WHERE code=%s), org_unit_id=(SELECT id FROM hr.org_units WHERE code='KD1') WHERE code=%s", (TKD, NVKD2))


async def test_appointment_trial_failed(as_, admin_db):
    mgr, hrd, ceo, cnb = as_("truongkd"), as_("giamdoc"), as_("tonggd"), as_("cnb")
    a = dict(employee_code=NVKD, job_title="Trưởng nhóm kinh doanh", reason="Loại A nửa cuối năm")
    err(await hrd("appointment_propose", **a))
    assert "chính mình" in err(await mgr("appointment_propose", team_codes=[NVKD], **a))
    q = await mgr("appointment_propose", team_codes=[NVKD2], **a)
    assert "thử thách 6 tháng" in q["summary"]
    r = await approve3(as_, q)
    assert r["move_status"] == "trial" and "MANAGER" in r["next_steps"][0]
    assert await emp(as_, NVKD) == ("KD1", TKD, "Trưởng nhóm kinh doanh") and (await emp(as_, NVKD2))[1] == NVKD
    m = (await as_("nvkd")("personnel_move_list"))["moves"][0]
    end = date.fromisoformat(m["trial_end"])
    assert 180 <= (end - TODAY).days <= 183 and m["previous_job_title"] == "Chuyên viên kinh doanh"
    assert NVKD in str((await cnb("my_task_list"))["personnel_actions"])
    # Trong lúc thử thách: không điều chuyển, chưa trình "đạt" sớm được
    assert "thử thách" in err(await mgr("employee_transfer_propose", employee_code=NVKD, unit_code="CNTT", reason="chuyển ngang"))
    k = dict(employee_code=NVKD, feedback="Cần thêm kinh nghiệm quản lý", reason="nội bộ: nhóm phản ánh")
    assert "trình kết quả đạt từ" in err(await mgr("appointment_result_propose", result="confirm", **k))
    q = await mgr("appointment_result_propose", result="fail", **k)
    assert "đang chờ" in err(await mgr("appointment_result_propose", result="fail", **k))
    err(await as_("nvkd")("change_request_get", request_id=q["request_id"]))
    r = await approve3(as_, q)
    assert r["move_status"] == "reverted" and r["still_reporting_to_them"] == []
    assert await emp(as_, NVKD) == ("KD1", TKD, "Chuyên viên kinh doanh") and (await emp(as_, NVKD2))[1] == TKD
    m = str((await as_("nvkd")("personnel_move_list"))["moves"][0])
    assert "Cần thêm kinh nghiệm" in m and "nội bộ" not in m


async def test_appointment_trial_passed_and_ceo_as_manager(as_, admin_db):
    hrd, ceo = as_("giamdoc"), as_("tonggd")
    # Giám đốc nhân sự là quản lý trực tiếp: vừa trình vừa review, tổng giám đốc duyệt
    q = await hrd("appointment_propose", employee_code=NVIT, job_title="Trưởng phòng Công nghệ", reason="mở rộng đội")
    await approve3(as_, q)
    ago(admin_db, 160)
    a = [x for x in (await hrd("my_task_list"))["personnel_actions"] if "due" in x]
    assert len(a) == 1 and a[0]["employee"].startswith(NVIT) and a[0]["overdue"] is False
    k = dict(employee_code=NVIT, result="confirm", feedback="Quản lý tốt", reason="đủ điều kiện")
    await approve3(as_, await hrd("appointment_result_propose", **k))
    assert (await emp(as_, NVIT))[2] == "Trưởng phòng Công nghệ"
    assert [m["job_title"] for m in (await as_("nvit")("personnel_move_list", status="confirmed"))["moves"]] == ["Trưởng phòng Công nghệ"]
    # Tổng giám đốc trình cho người mình quản lý: chỉ duyệt được sau khi người khác review
    admin_db.execute("UPDATE hr.employees SET manager_id=(SELECT id FROM hr.employees WHERE code=%s) WHERE code=%s", (CEO, CNB))
    q = await ceo("employee_transfer_propose", employee_code=CNB, job_title="Trưởng nhóm lương", reason="phân công mới")
    assert "tự duyệt" in err(await ceo("change_request_decide", request_id=q["request_id"], decision="approve"))
    assert (await approve3(as_, q))["move_status"] == "done"
    # Về chính giám đốc nhân sự do tổng giám đốc trình: không ai khác review nên không thể một mình quyết định
    q = await ceo("employee_transfer_propose", employee_code=DIR, job_title="Phó tổng giám đốc", reason="sắp xếp lại")
    assert "tự duyệt" in err(await ceo("change_request_decide", request_id=q["request_id"], decision="approve"))
    await ceo("change_request_cancel", request_id=q["request_id"])


async def test_db_enforces_steps(env, as_):
    q = await as_("cnb")("compensation_change_propose", employee_code=NVKD2, base_salary=30_000_000, allowance=0, effective_from="2027-03-01", reason="kiểm tra")
    rid = q["request_id"]
    approve = f"UPDATE hr.change_requests SET status='approved', decided_by=hr.me(), decided_at=now() WHERE id={rid}"
    ins = "INSERT INTO hr.compensation(employee_id,base_salary,effective_from,change_request_id) SELECT id,{},'2027-03-01',{} FROM hr.employees WHERE code='{}'"
    def run(who, *qs):
        with psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (f"demo-{who}",))
            n = [c.execute(x).rowcount for x in qs]
            c.rollback()
            return n
    for who in ("tonggd", "giamdoc"):
        with pytest.raises(psycopg.Error, match="chưa được giám đốc nhân sự review"):
            run(who, approve)
    for who, qs in [
        ("tonggd", [f"UPDATE hr.change_requests SET reviewed_by=hr.me() WHERE id={rid}"]),
        ("tonggd", [ins.format(30_000_000, rid, NVKD2)]),                          # chưa duyệt
        ("hrkd", [f"UPDATE hr.employees SET termination_date='2027-01-01' WHERE code='{NVKD}'"]), ("hrkd", [f"UPDATE hr.employees SET job_title='x' WHERE code='{NVKD}'"]),
        ("tonggd", ["UPDATE hr.personnel_moves SET status='confirmed'"]), ("tonggd", ["SELECT hr.apply_due_moves()"]),
        ("tonggd", [f"SELECT hr.move_record({rid})"])]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            run(who, *qs)
    assert run("tonggd", "UPDATE hr.employees SET job_title='x'") == [0]
    await as_("giamdoc")("change_request_review", request_id=rid, decision="endorse")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        run("giamdoc", approve)                                 # người review không duyệt được
    with pytest.raises(psycopg.errors.InsufficientPrivilege):   # duyệt một đằng, ghi một nẻo
        run("tonggd", approve, ins.format(99_000_000, rid, NVKD2))
    assert run("tonggd", approve, ins.format(30_000_000, rid, NVKD2)) == [1, 1]
