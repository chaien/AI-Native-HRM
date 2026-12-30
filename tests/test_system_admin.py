"""Vai trò SYSTEM_ADMIN và tài khoản system tạo sẵn."""

import psycopg
import pytest
from conftest import ADMIN, As

from hrm import cli
from hrm.storage.db import MIGRATIONS


class Sub(As):
    """Đăng nhập bằng đúng mã định danh, không thêm demo-."""

    def http(self, token=None):
        return super().http(cli.dev_token(self.env.cfg, self.who, d=self.env.keys))


@pytest.fixture
def system(env):
    return Sub(env, "local:system")


async def test_created_on_first_migrate(system, admin_db):
    me = await system("whoami")
    assert me["username"] == "system" and me["roles"] == ["SYSTEM_ADMIN"]
    tools = await system.tools()
    assert {"system_user_create", "system_role_assign", "access_user_list"} <= set(tools)
    assert not {"employee_search", "access_user_create_propose", "access_user_status_set"} & set(tools)
    assert not admin_db.execute("SELECT 1 FROM hr.local_credentials").fetchone(), "không có mật khẩu mặc định"


async def test_create_and_assign_without_approval(env, system, as_, admin_db):
    r = await system("system_user_create", username="An.QT", external_id="local:An.QT", display_name="An", role_codes=["ACCESS_ADMIN"])
    assert r["username"] == "an.qt" and "set-password an.qt" in r["next_step"]
    assert (await Sub(env, "local:an.qt")("whoami"))["roles"] == ["ACCESS_ADMIN"]
    await system("system_user_create", username="binh", external_id="S-1-5-21-1-2-3-4", display_name="Bình")
    for role in ("ACCESS_APPROVER", "AUDITOR", "ETL_SERVICE", "OPERATOR"):
        await system("system_role_assign", username="binh", role_code=role)
    assert (await Sub(env, "S-1-5-21-1-2-3-4")("whoami"))["roles"] == ["ACCESS_APPROVER", "AUDITOR", "ETL_SERVICE", "OPERATOR"]
    log = admin_db.execute("SELECT count(*) FROM hr.audit_log WHERE tool LIKE 'system_%' AND outcome='ok' AND args->>'username' IN ('An.QT','binh')").fetchone()[0]
    assert log == 6
    assert admin_db.execute("SELECT args->'role_codes' FROM hr.audit_log WHERE args->>'username'='An.QT'").fetchone()[0] == ["ACCESS_ADMIN"]


async def test_limits(system, as_):
    assert (await system("system_role_assign", username="binh", role_code="HR_DIRECTOR")).error
    assert (await system("system_role_assign", username="binh", role_code="SYSTEM_ADMIN")).error
    assert "tự gán" in (await system("system_role_assign", username="system", role_code="AUDITOR")).error
    assert "do quản trị hệ thống tạo" in (await system("system_role_assign", username="nvkd", role_code="ACCESS_ADMIN")).error
    assert "đã được dùng" in (await system("system_user_create", username="nvkd", external_id="x", display_name="X")).error
    assert (await system("system_user_create", username="trong", external_id="  ", display_name="X")).error
    for who in ("quyen1", "quyen2", "giamdoc", "tonggd"):
        assert (await as_(who)("system_user_create", username="lau", external_id="lau", display_name="X")).error


def test_database_enforces_limits(env):
    """Bỏ qua lớp ứng dụng: RLS vẫn chặn."""
    ok = "INSERT INTO hr.users(username,external_id,display_name,created_by) VALUES ('moi','moi','Mới',hr.me())"
    role = "INSERT INTO hr.user_roles(user_id,role_code) SELECT id,'{}' FROM hr.users WHERE username='{}'"
    emp = "INSERT INTO hr.users(username,external_id,display_name,created_by,employee_id) SELECT 'm2','m2','M',hr.me(),%s::uuid"
    with psycopg.connect(ADMIN) as c:
        eid = str(c.execute("INSERT INTO hr.employees(code,full_name,job_title,org_unit_id,hire_date) SELECT 'NV99999','T','T',org_unit_id,'2024-01-01' FROM hr.employees LIMIT 1 RETURNING id").fetchone()[0])
    bad = [("local:system", emp.replace("%s", f"'{eid}'")), ("local:system", ok.replace("hr.me()", "NULL")),
           ("local:system", role.format("AUDITOR", "nvkd")), ("local:system", role.format("AUDITOR", "system")),
           ("local:system", ok + "; " + role.format("CEO", "moi")), ("local:system", ok + "; " + role.format("SYSTEM_ADMIN", "moi")),
           ("demo-quyen1", ok)]
    for who, stmt in [("local:system", ok + "; " + role.format("AUDITOR", "moi")), *bad]:
        with psycopg.connect(env.app_url) as c:
            c.execute("SELECT * FROM hr.begin_session(%s)", (who,))
            if (who, stmt) in bad:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    c.execute(stmt)
            else:
                c.execute(stmt)
            c.rollback()


def test_existing_user_named_system_gets_nothing(env):
    """Nâng cấp database đã có người tên system: không tự cấp quyền cho người đó."""
    with psycopg.connect(ADMIN) as c:
        c.execute("UPDATE hr.users SET external_id='nguoi-khac' WHERE username='system'")
        c.execute("DELETE FROM hr.user_roles WHERE role_code='SYSTEM_ADMIN'")
        c.execute("WITH u AS (" + (MIGRATIONS / "017_system_admin.sql").read_text(encoding="utf-8").split("WITH u AS (")[1])
        assert not c.execute("SELECT 1 FROM hr.user_roles WHERE role_code='SYSTEM_ADMIN'").fetchone()
        c.rollback()
