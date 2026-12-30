"""Nhập hàng loạt hồ sơ và lương; gắn tài khoản có sẵn với hồ sơ."""

import datetime

import openpyxl
import psycopg
import pytest

from hrm.domain.imports import EMPLOYEE, SALARY
from test_hrm import NVKD, err

HEAD = "code,full_name,job_title,unit_code,hire_date,manager_code,work_email,date_of_birth,phone,national_id,bank_name,bank_account,contract_no,contract_type,contract_start,contract_end\n"
A = 'KD-01,Đinh Thị Một,Trưởng nhóm,kd1,2020-03-02,NV00002,MOT@example.com,1990-01-02,0912345678,001090000001,Ngân hàng A,001122,HD-01,indefinite,2020-03-02,\n'
B = 'KD-02,Đinh Văn Hai,Nhân viên,KD1,15/06/2024,KD-01,,,,,,,,,,\n'


def rows(db, sql):
    return db.execute(sql).fetchall()


async def approve(as_, r, who="giamdoc"):
    return await as_(who)("change_request_decide", request_id=r["request_id"], decision="approve")


async def test_errors_by_row(as_):
    hr = as_("hrkd")
    for bad, text in [("code,luong\nX,1", "Cột không dùng được: luong"), ("full_name\nA", "cột code"), ("code,full_name\n,A", "thiếu mã"), ("code,full_name\nX,A\nx,B", "hai lần"),
                      ("code,address\nX,Số 1, phố 2", "3 ô")]:
        assert text in err(await hr("import_draft", kind="employees", data=bad))
    r = await hr("import_draft", kind="employees", data=HEAD
        + "X1,Một,NV,KD1,2024-13-01,X2,sai,2015-01-01,912345678,1090000001,NH,,H,probation,2024-01-01,2024-03-01\n"
        + "X2,Hai,NV,CNTT,2024-01-01,X1,,,,000000000002,,,HD-NV00003,indefinite,2024-01-01,\n"
        + "NV00003,Ba,,KD77,2024-01-01,NV99999,NVKD@example.com,2012-01-01,,,,,,,,\n")
    e = {x["code"]: " | ".join(x["problems"]) for x in r["errors"]}
    for t in ("hire_date", "bỏ số 0", "điện thoại", "email công việc", "đi cùng nhau", "2 tháng", "vòng lặp"):
        assert t in e["X1"], t
    for t in ("không được tạo nhân viên trong đơn vị CNTT", "national_id đã có", "contract_no đã có"):
        assert t in e["X2"], t
    for t in ("thiếu job_title", "không có đơn vị KD77", "quản lý NV99999", "work_email đã có", "đã có trong hệ thống", "15 tuổi"):
        assert t in e["NV00003"], t
    assert "Còn 3 dòng lỗi" in err(await hr("import_submit", kind="employees", expected_rows=3, reason="thử"))
    # Hai tháng đúng hạn thì được; sửa từng ô, bỏ từng dòng
    r = await hr("import_draft", kind="employees", mode="update", remove_codes=["X2", "NV00003"],
                 data="code,hire_date,manager_code,work_email,date_of_birth,phone,national_id,bank_account,contract_end\nX1,2024-01-01,-,-,-,-,-,123456,2024-02-29")
    # Ô trống giữ nguyên
    await hr("import_draft", kind="employees", mode="update", data="code,full_name,unit_code\nX1,,")
    assert (r["total_rows"], r["rows_with_errors"]) == (1, 0)
    x = (await hr("import_rows", kind="employees"))["rows"][0]
    assert (x["full_name"], x["unit_code"], x["phone"]) == ("Một", "KD1", "")
    await hr("import_draft", kind="employees", mode="discard")
    assert (await hr("import_rows", kind="employees"))["total"] == 0


async def test_broken_read_rejected(as_):
    """Đọc Excel như số: CCCD, điện thoại lộ lỗi nhưng số tài khoản thì không, nên phải từ chối cả lần gửi."""
    hr, h = as_("hrkd"), "code,full_name,job_title,unit_code,hire_date,phone,national_id,tax_code,bank_name,bank_account\n"
    row = "{0},Người {0},NV,KD1,2024-01-01,{1},{2},{3},NH,{4}\n"
    ok = [row.format(f"T{i}", f"09010001{i}", f"0010880001{i}", "", f"00100001{i}") for i in (11, 12, 13)]
    lost = [row.format(f"T{i}", f"9010001{i}", f"10880001{i}", "", f"100001{i}") for i in (11, 12)]
    assert "Đọc lại file" in err(await hr("import_draft", kind="employees", data=h + "".join(lost) + ok[2]))
    assert (await hr("import_rows", kind="employees"))["total"] == 0
    r = await hr("import_draft", kind="employees", data=h + "".join(ok[1:]) + lost[0])
    assert [e["code"] for e in r["errors"]] == ["T11"] and any("số tài khoản" in w["note"] and w["codes"] == ["T11"] for w in r["warnings"])
    r = await hr("import_draft", kind="employees", data=h + row.format("T1", "0901000111", "001088000111", "1088000111", "0011"))
    assert "mất hai số 0" in r["errors"][0]["problems"][0]
    for bad in (row.format("VIDU", "", "", "", "1"), "NV00101,Nguyễn Văn Ví Dụ,NV,KD1,2024-01-01,,,,,\n"):
        assert "dòng ví dụ" in err(await hr("import_draft", kind="employees", data=h + bad))
    await hr("import_draft", kind="employees", mode="discard")


async def test_employee_import(as_, admin_db):
    hr = as_("hrkd")
    r = await hr("import_draft", kind="employees", data=HEAD + A)
    assert r["rows_with_errors"] == 0 and r["next_step"].startswith("CHƯA lưu")
    r = await hr("import_draft", kind="employees", mode="update", data=HEAD.replace(",", ";") + B.replace(",", ";"))
    assert (r["total_rows"], r["totals"]) == (2, {"by_unit": {"KD1": 2}}) and {"note": "chưa có CCCD", "count": 1, "codes": ["KD-02"]} in r["warnings"]
    assert "có 2 người, không phải 3" in err(await hr("import_submit", kind="employees", expected_rows=3, reason="Khởi tạo"))
    r = await hr("import_submit", kind="employees", expected_rows=2, reason="Khởi tạo")
    assert "đang chờ duyệt" in err(await hr("import_draft", kind="employees", data=HEAD + A))
    err(await approve(as_, r, "hrkd"))
    err(await as_("nvkd")("import_rows", kind="employees", request_id=r["request_id"]))
    err(await as_("cnb")("import_rows", kind="employees", request_id=r["request_id"]))
    boss = as_("giamdoc")
    g = await boss("change_request_get", request_id=r["request_id"])
    assert g["proposed"]["row_count"] == 2 and "001090000001" not in str(g)
    assert (await boss("import_rows", kind="employees", request_id=r["request_id"], employee_code="KD-01"))["rows"][0]["national_id"] == "001090000001"
    assert not rows(admin_db, "SELECT 1 FROM hr.employees WHERE code LIKE 'KD-%'")
    assert (await approve(as_, r))["created"] == 2
    e = await boss("employee_get", employee_code="KD-01", include=["personal", "identity", "contracts"])
    assert (e["unit_code"], e["manager"][:7], e["work_email"], e["personal"]["phone"], e["identity"]["bank_account"]) == ("KD1", "NV00002", "mot@example.com", "0912345678", "001122")
    assert e["contracts"][0]["contract_no"] == "HD-01"
    e = await boss("employee_get", employee_code="KD-02", include=["contracts"])
    assert (e["manager"], e["hire_date"], e["contracts"]) == ("KD-01 - Đinh Thị Một", "2024-06-15", [])
    assert not rows(admin_db, "SELECT 1 FROM hr.import_drafts")
    assert "HD-01" not in str(rows(admin_db, "SELECT args FROM hr.audit_log WHERE tool LIKE 'import%'"))


async def test_all_or_nothing(as_, admin_db):
    """Dữ liệu đổi trong lúc chờ duyệt: không dòng nào được ghi, yêu cầu vẫn chờ."""
    hr = as_("hrkd")
    await hr("import_draft", kind="employees", data="code,full_name,job_title,unit_code,hire_date\nZ1,Một,NV,KD1,2024-01-01\nNV00500,Hai,NV,KD1,2024-01-01")
    r = await hr("import_submit", kind="employees", expected_rows=2, reason="Khởi tạo")
    admin_db.execute("SELECT setval('hr.employee_code_seq', 499)")
    new = await hr("employee_create", full_name="Tới Trước", job_title="NV", unit_code="KD1", hire_date="2024-01-01")
    assert new["code"] == "NV00500" and "NV00500" in err(await approve(as_, r))
    assert not rows(admin_db, "SELECT 1 FROM hr.employees WHERE code='Z1'")
    await hr("change_request_cancel", request_id=r["request_id"])
    await hr("import_draft", kind="employees", mode="update", remove_codes=["NV00500"], data="code,full_name,job_title,unit_code,hire_date\nNV00501,Hai,NV,KD1,2024-01-01")
    r = await hr("import_submit", kind="employees", expected_rows=2, reason="Khởi tạo")
    assert (await approve(as_, r))["created"] == 2
    # Mã tự cấp bỏ qua mã đã nhập
    assert (await hr("employee_create", full_name="Tới Sau", job_title="NV", unit_code="KD1", hire_date="2024-01-01"))["code"] == "NV00502"


async def test_salary_import(as_, admin_db):
    cnb = as_("cnb")
    err(await as_("hrkd")("import_draft", kind="salaries", data="code\nKD-01"))
    err(await cnb("import_draft", kind="employees", data=HEAD + A))
    head = "code,base_salary,allowance,effective_from\n"
    r = await cnb("import_draft", kind="salaries", data=head + "KD-01,20.000.000,0,2020-03-02\nKD-02,15000000,,2020-01-01\nNV00001,1,0,2027-01-01\nNV00008,1,0,2027-01-01\nNV00003,30000000,0,2024-01-15\nAI,1,0,2027-01-01")
    e = {x["code"]: " | ".join(x["problems"]) for x in r["errors"]}
    assert "chỉ ghi chữ số" in e["KD-01"] and "ghi 0" in e["KD-02"] and "trước ngày vào làm" in e["KD-02"] and "nhập và duyệt hồ sơ" in e["AI"]
    assert "trình riêng" in e["NV00001"] and "trình riêng" in e["NV00008"] and "đã có mức lương" in e["NV00003"]
    r = await cnb("import_draft", kind="salaries", data=head + "KD-01,20000000,1000000,2020-03-02\nKD-02,2000000,0,2024-06-15\nNV00003,70000000,1000000,2027-02-01")
    assert not r["errors"] and r["totals"] == {"total_base_salary": 92000000, "total_allowance": 2000000, "first_salary": 2, "salary_changes": 1, "current_total_of_changed": 23000000}
    assert {w["note"][:12] for w in r["warnings"]} == {"lương cơ bản", "lương thay đ"}
    r = await cnb("import_submit", kind="salaries", expected_rows=3, reason="Khởi tạo lương")
    assert "review" in r["next_step"]
    assert "Chưa đúng bước" in err(await approve(as_, r, "tonggd"))
    err(await as_("hrkd")("import_rows", kind="salaries", request_id=r["request_id"]))
    assert r["request_id"] in [a.get("request_id") for a in (await as_("giamdoc")("my_task_list"))["personnel_actions"]]
    await as_("giamdoc")("change_request_review", request_id=r["request_id"], decision="endorse")
    err(await approve(as_, r, "giamdoc"))
    assert (await approve(as_, r, "tonggd"))["applied"] == 3
    c = (await cnb("employee_get", employee_code="KD-01", include=["compensation"]))["compensation"]
    assert [(x["base_salary"], x["allowance"], x["effective_from"]) for x in c] == [(20000000, 1000000, "2020-03-02")]


async def test_db_guards(env, as_, admin_db):
    """Bỏ qua lớp nghiệp vụ, dùng thẳng kết nối của ứng dụng."""
    def attack(who, *sqls):
        with psycopg.connect(env.app_url) as c, pytest.raises(psycopg.Error) as e:
            c.execute("SELECT * FROM hr.begin_session(%s)", (f"demo-{who}",))
            for q in sqls:
                c.execute(q)
        return str(e.value)
    req = "INSERT INTO hr.change_requests(kind,summary,payload,reason,requested_by) VALUES ('{}','x','{}','x',hr.me())"
    pay = '{"rows":[{"code":"NV00001","base_salary":1,"allowance":0,"position_allowance":0,"effective_from":"2027-03-01"}]}'
    assert "row-level security" in attack("hrkd", req.format("salary_import", pay))
    assert "row-level security" in attack("cnb", req.format("employee_import", '{"rows":[]}'))
    assert "row-level security" in attack("nvkd", "INSERT INTO hr.import_drafts(user_id,kind,rows) VALUES (hr.me(),'employee_import','[]')")
    # Danh sách lương có chính người review: database chặn dù lớp nghiệp vụ bỏ sót
    with psycopg.connect(env.app_url) as c:
        c.execute("SELECT * FROM hr.begin_session('demo-cnb')")
        rid = c.execute(req.format("salary_import", pay) + " RETURNING id").fetchone()[0]
    assert "chính bạn" in err(await as_("giamdoc")("change_request_review", request_id=rid, decision="endorse"))
    assert "chưa được bạn duyệt" in attack("tonggd", f"SELECT hr.import_apply_salaries({rid})")
    await as_("giamdoc")("change_request_review", request_id=rid, decision="reject", note="tách dòng của tôi")
    # Người lập nhét đơn vị ngoài phạm vi: bị chặn khi áp dụng
    with psycopg.connect(env.app_url) as c:
        c.execute("SELECT * FROM hr.begin_session('demo-hrkd')")
        rid = c.execute(req.format("employee_import", '{"rows":[{"code":"Q1","full_name":"Q","job_title":"Q","unit_code":"CNTT","hire_date":"2024-01-01"}]}') + " RETURNING id").fetchone()[0]
    assert "không còn quyền tạo nhân viên" in err(await as_("giamdoc")("change_request_decide", request_id=rid, decision="approve"))
    await as_("giamdoc")("change_request_decide", request_id=rid, decision="reject", note="sai đơn vị")


async def test_link_account(as_, admin_db):
    q1, q2 = as_("quyen1"), as_("quyen2")
    r = await q1("access_user_create_propose", username="mot", external_id="demo-mot", display_name="Đinh Thị Một", reason="Có trước hồ sơ")
    await q2("change_request_decide", request_id=r["request_id"], decision="approve")
    assert "đã gắn" in err(await q1("access_user_link_propose", username="nvkd", employee_code="KD-01", reason="đổi người"))
    assert "đã có tài khoản" in err(await q1("access_user_link_propose", username="mot", employee_code=NVKD, reason="chiếm hồ sơ"))
    r = await q1("access_user_link_propose", username="mot", employee_code="KD-01", reason="Đã nhập hồ sơ")
    err(await q1("change_request_decide", request_id=r["request_id"], decision="approve"))
    await q2("change_request_decide", request_id=r["request_id"], decision="approve")
    me = await as_("mot")("whoami")
    assert me["employee"].startswith("KD-01") and me["roles"] == ["EMPLOYEE"]


@pytest.mark.parametrize("name,cols", [("mau-ho-so-nhan-vien", EMPLOYEE), ("mau-luong", SALARY)])
def test_templates_match(name, cols):
    ws = openpyxl.load_workbook(f"docs/mau-nhap-lieu/{name}.xlsx").worksheets[0]
    assert [str(c.value).strip("* ") for c in ws[1]] == list(cols.values())
    assert all(c.number_format in ("@", "dd/mm/yyyy", "#,##0") for c in ws[2]) and isinstance(ws.cell(2, len(cols) if name == "mau-luong" else 5).value, datetime.datetime)
