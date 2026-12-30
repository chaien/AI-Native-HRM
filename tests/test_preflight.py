import psycopg

from hrm import cli, preflight
from hrm.config import Settings


def levels(rows):
    return {t.split(":")[0]: lv for lv, t in rows}


async def test_check_flags_demo_setup(env):
    rows = list(preflight.run(env.cfg))
    text = "\n".join(f"[{lv}] {t}" for lv, t in rows)
    for bad in ("HR_PUBLIC_URL", "HR_ISSUER", "HR_JWKS_FILE", "GIẢ", "Mật khẩu hr_app", "tài khoản mẫu"):
        assert any(lv == "LỖI" and bad in t for lv, t in rows), bad
    assert "[OK] Tài khoản database chịu phân quyền dữ liệu" in text and "[OK] Database đủ" in text and "[OK] Quản trị quyền: 1 người đề nghị, 1 người duyệt" in text
    from conftest import ADMIN
    rows = list(preflight.run(env.cfg.model_copy(update={"db_url": ADMIN})))
    assert any(lv == "LỖI" and "vượt được phân quyền" in t for lv, t in rows)
    dead = psycopg.conninfo.make_conninfo(env.app_url, password="sai", dbname="khong_co")
    assert ("LỖI", "Database: OperationalError") in list(preflight.run(env.cfg.model_copy(update={"db_url": dead})))


async def test_check_token(env):
    good = cli.dev_token(env.cfg, "demo-nvkd", d=env.keys)
    assert {lv for lv, _ in preflight.token(env.cfg, good)} == {"OK"}
    bad = list(preflight.token(env.cfg, cli.dev_token(env.cfg, "x", d=env.keys, aud="khác")))
    assert [lv for lv, _ in bad] == ["OK", "LỖI", "OK", "LỖI"]
    assert "không phải JWT" in next(iter(preflight.token(env.cfg, "ya29.abc")))[1]
    assert isinstance(env.cfg, Settings)
