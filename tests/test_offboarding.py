"""Chặng 7. Tuyến mẫu: tonggd <- giamdoc <- truongkd, nvit, hrkd, cnb; truongkd <- nvkd, nvkd2."""

from datetime import date, timedelta

import psycopg
import pytest

from test_hrm import DIR, HRKD, NVIT, NVKD, NVKD2, TKD, approve3, err

TODAY = date.today()
IN = lambda n: (TODAY + timedelta(days=n)).isoformat()


async def get(u, code=None):
    return await u("offboarding_get", **({"employee_code": code} if code else {}))


def test_notice_by_contract(admin_db):
    def earliest(kind, start, end, on="2026-03-02"):  # thứ hai
        with admin_db.transaction(force_rollback=True):
            admin_db.execute("UPDATE hr.contracts SET contract_type=%s, start_date=%s, end_date=%s WHERE contract_no='HD-NV00003'", (kind, start, end))
            return str(admin_db.execute("SELECT hr.notice_earliest((SELECT id FROM hr.employees WHERE code='NV00003'), %s)", (on,)).fetchone()[0])
    assert earliest("indefinite", "2024-01-01", None) == "2026-04-16"
    assert earliest("fixed_term", "2026-01-01", "2026-12-31") == "2026-04-01"      # đúng 12 tháng
    assert earliest("fixed_term", "2026-01-01", "2026-12-30") == "2026-03-05"      # dưới 12 tháng: 3 ngày làm việc
    assert earliest("fixed_term", "2026-01-01", "2026-08-31", "2026-03-05") == "2026-03-10"  # qua cuối tuần
    assert earliest("probation", "2026-02-01", "2026-03-31") == "2026-03-02"


async def test_submit_withdraw_confirm(as_):
    emp, mgr, hrd, ceo = as_("nvkd"), as_("truongkd"), as_("giamdoc"), as_("tonggd")
    assert "trước hôm nay" in err(await emp("resignation_submit", last_day=IN(-1), reason="lý do riêng"))
    r = await emp("resignation_submit", last_day=IN(10), reason="việc gia đình")
    assert "sớm nhất" in r["warning"]
    assert "đang xử lý" in err(await emp("resignation_submit", last_day=IN(60), reason="nộp lại"))
    assert NVKD in str((await mgr("my_task_list"))["offboarding_actions"])
    assert (await get(as_("nvkd"), None))["resignations"][0]["short_notice"]
    err(await get(as_("nvkd2"), NVKD))                                              # đồng nghiệp không thấy
    assert "quản lý trực tiếp" in err(await hrd("resignation_confirm", employee_code=NVKD, comment="cấp trên gián tiếp"))
    q = await mgr("resignation_confirm", employee_code=NVKD, comment="nội bộ: nên giữ lại")
    assert "chưa đủ" in q["summary"] and "nội bộ" not in str(await get(emp))
    # Rút đơn sau khi quản lý đã xác nhận: yêu cầu bị huỷ theo
    await emp("resignation_withdraw")
    assert (await mgr("change_request_get", request_id=q["request_id"]))["status"] == "cancelled"
    assert "đã được xử lý" in err(await hrd("change_request_review", request_id=q["request_id"], decision="endorse"))
    assert "rút được" in err(await emp("resignation_withdraw"))
    # Quản lý rút xác nhận: đơn quay lại chờ; tổng giám đốc từ chối: nhân viên thấy lý do
    await emp("resignation_submit", last_day=IN(50), reason="việc gia đình")
    q = await mgr("resignation_confirm", employee_code=NVKD, comment="đã trao đổi")
    await mgr("change_request_cancel", request_id=q["request_id"])
    assert (await get(emp))["resignations"][0]["status"] == "submitted"
    q = await mgr("resignation_confirm", employee_code=NVKD, comment="đã trao đổi")
    assert "review" in err(await ceo("change_request_decide", request_id=q["request_id"], decision="approve"))
    await hrd("change_request_review", request_id=q["request_id"], decision="endorse")
    await ceo("change_request_decide", request_id=q["request_id"], decision="reject", note="mời ở lại, sẽ trao đổi")
    r = (await get(emp))["resignations"][0]
    assert (r["status"], r["decision_note"]) == ("rejected", "mời ở lại, sẽ trao đổi")


async def test_handover(as_, admin_db):
    emp, mgr, hr, cnb = as_("nvkd"), as_("truongkd"), as_("hrkd"), as_("cnb")
    await emp("resignation_submit", last_day=IN(50), reason="chuyển ngành")
    await approve3(as_, await mgr("resignation_confirm", employee_code=NVKD, comment="đồng ý"))
    assert "đã được duyệt" in err(await emp("resignation_submit", last_day=IN(55), reason="đổi ngày"))
    assert await emp("leave_balance", year=2026)                                    # vẫn truy cập tới hết ngày cuối
    o = await get(hr, NVKD)
    item = {i["category"]: i["item_id"] for i in o["offboarding"]["items"]}
    assert set(item) == {"asset", "work", "debt"} and o["leave"]["annual_leave_to_be_paid"] >= 0 and o["offboarding"]["final_pay_by"] > IN(50)
    assert "leave" not in await get(cnb, NVKD)                                       # không có quyền xem phép
    # Mỗi bên chỉ xác nhận phần của mình; người nghỉ không tự xác nhận
    for u in (emp, mgr, cnb):
        err(await u("offboarding_item_update", item_id=item["asset"], status="done"))
    err(await as_("giamdoc")("offboarding_item_update", item_id=item["work"], status="done"))  # không phải quản lý trực tiếp
    assert "vướng" in err(await cnb("offboarding_item_update", item_id=item["debt"], status="issue", amount=5_000_000))
    assert "issue" in err(await cnb("offboarding_item_update", item_id=item["debt"], status="done", amount=5_000_000))
    await cnb("offboarding_item_update", item_id=item["debt"], status="issue", amount=5_000_000, note="chưa hoàn tạm ứng")
    laptop = (await hr("offboarding_item_add", employee_code=NVKD, category="asset", title="Laptop số 12"))["item_id"]
    err(await mgr("offboarding_item_add", employee_code=NVKD, category="asset", title="Xe"))
    for u, i in ((hr, item["asset"]), (hr, laptop), (mgr, item["work"])):
        await u("offboarding_item_update", item_id=i, status="done")
    row = next(x for x in (await as_("giamdoc")("offboarding_list"))["handovers"] if NVKD in x["employee"])
    assert (row["done"], row["total"], row["issues"], row["debt"]) == (3, 4, 1, 5_000_000)
    assert [a["item_id"] for a in (await cnb("my_task_list"))["offboarding_actions"] if NVKD in a["employee"]] == [item["debt"]]
    await cnb("offboarding_item_update", item_id=item["debt"], status="done", note="đã hoàn")
    assert (await get(cnb, NVKD))["offboarding"]["all_done"]


async def test_manager_leaves(as_, admin_db):
    hr, hrd, ceo = as_("hrkd"), as_("giamdoc"), as_("tonggd")
    a = dict(employee_code=TKD, last_day=IN(5), reason="hết hợp đồng")
    err(await as_("nvkd2")("employee_termination_propose", **a))
    q = await hr("employee_termination_propose", successor_code=NVKD2, **a)
    await approve3(as_, q)
    assert (await ceo("change_request_get", request_id=q["request_id"]))["current"]["direct_reports"] == 2
    def mgr_of(code):
        return admin_db.execute("SELECT m.code FROM hr.employees e JOIN hr.employees m ON m.id=e.manager_id WHERE e.code=%s", (code,)).fetchone()[0]
    assert mgr_of(NVKD) == TKD
    # Hết ngày cuối: mất truy cập, đội chuyển cho người tiếp nhận; người tiếp nhận lên báo cáo cho cấp trên
    admin_db.execute("UPDATE hr.employees SET termination_date=current_date-1 WHERE code=%s", (TKD,))
    admin_db.execute("UPDATE hr.offboardings SET last_day=current_date-1 WHERE employee_id=(SELECT id FROM hr.employees WHERE code=%s)", (TKD,))
    err(await as_("truongkd")("whoami"))
    await as_("kiemtoan")("whoami")
    assert (mgr_of(NVKD), mgr_of(NVKD2)) == (NVKD2, DIR)
    # Không chỉ định: về quản lý cấp trên
    admin_db.execute("UPDATE hr.employees SET manager_id=(SELECT id FROM hr.employees WHERE code=%s) WHERE code=%s", (NVIT, HRKD))
    await approve3(as_, await hrd("employee_termination_propose", employee_code=NVIT, last_day=IN(-1), reason="thoả thuận"))
    await as_("kiemtoan")("whoami")
    assert mgr_of(HRKD) == DIR


async def test_db_guards(env):
    def run(who, q):
        with psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (f"demo-{who}",))
            cur = c.execute(q)
            return cur.fetchall() if cur.description else cur.rowcount
    for who, q in [("tonggd", "SELECT hr.exit_record(1)"), ("cnb", "UPDATE hr.offboarding_items SET status='done'"), ("nvkd", "SELECT hr.apply_due_exits()"),
                   ("nvkd", "UPDATE hr.resignations SET status='approved'"), ("nvkd2", "SELECT hr.offboarding_item_save(1,NULL,NULL,NULL,'done',NULL,NULL)")]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            run(who, q)
    assert run("nvkd2", "SELECT count(*) FROM hr.resignations WHERE employee_id IS DISTINCT FROM hr.my_employee_id()") == [(0,)]
