"""Database chấm công (dùng chính PostgreSQL test làm nguồn) và cầu nối đăng nhập Entra."""

import json
from datetime import date
from urllib.parse import parse_qs, urlsplit

import httpx2
import jwt
import pytest

from conftest import ADMIN
from hrm import cli
from hrm.config import Settings
from hrm.integrations.attendance_source import make_source
from hrm.mcp_layer.auth import register_entra_bridge
from hrm.mcp_layer.server import build_app
from test_hrm import NVKD, NVKD2

QUERY = "SELECT id AS ref, ma AS badge, gio AS at FROM public.may_cham_cong WHERE gio >= %(start)s AND gio < %(end)s"
TENANT, CLIENT = "11111111-2222-3333-4444-555555555555", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


@pytest.fixture
def clock(env, admin_db):
    admin_db.execute("SET timezone='Asia/Ho_Chi_Minh'")
    admin_db.execute("DROP TABLE IF EXISTS public.may_cham_cong")
    admin_db.execute("CREATE TABLE public.may_cham_cong(id serial, ma text, gio timestamp)")
    yield env.cfg.model_copy(update={"attendance_source": "database", "attendance_db_url": ADMIN, "attendance_query": QUERY, "attendance_tls": "off"})
    admin_db.execute("DROP TABLE public.may_cham_cong")


async def test_database_source(clock, admin_db):
    def status(code, day):
        admin_db.execute("SELECT set_config('hr.user_id',(SELECT id::text FROM hr.users WHERE username='cnb'),false)")
        return admin_db.execute("SELECT status FROM hr.attendance_days(ARRAY(SELECT id FROM hr.employees WHERE code=%s),%s,%s)", (code, day, day)).fetchone()[0]
    # Thứ hai 6/7 và thứ tư 8/7 có dữ liệu; thứ ba 7/7 máy hỏng
    admin_db.execute("INSERT INTO public.may_cham_cong(ma,gio) VALUES (%s,'2026-07-06 07:55'),(%s,'2026-07-06 17:05'),(' nv00003 ','2026-07-08 07:50'),('NV00003','2026-07-08 17:01'),('999','2026-07-08 08:00')",
                     (NVKD, NVKD))
    out = await cli.etl_attendance(clock, date(2026, 7, 6), date(2026, 7, 8))
    assert (out["extracted"], out["loaded"], out["unmatched_badges"], out["days_without_data"]) == (5, 4, ["999"], ["2026-07-07"])
    assert "CHƯA được ghi nhận" in out["warning"]
    assert [status(NVKD, f"2026-07-0{d}") for d in (6, 7, 8)] == ["ok", "no_data", "ok"]
    assert [status(NVKD2, f"2026-07-0{d}") for d in (6, 7)] == ["absent", "no_data"]     # máy hỏng thì không ai bị tính vắng
    at = admin_db.execute("SELECT min(punched_at) AT TIME ZONE 'UTC' FROM hr.attendance_punches WHERE source='database'").fetchone()[0]
    assert str(at) == "2026-07-06 00:55:00"                                             # giờ Việt Nam
    # Máy đẩy bù: chạy lại chỉ nạp phần mới
    admin_db.execute("INSERT INTO public.may_cham_cong(ma,gio) VALUES (%s,'2026-07-07 08:00'),(%s,'2026-07-07 17:00')", (NVKD, NVKD))
    out = await cli.etl_attendance(clock, date(2026, 7, 6), date(2026, 7, 8))
    assert (out["loaded"], out["duplicates"], out["days_without_data"]) == (2, 4, []) and status(NVKD, "2026-07-07") == "ok"


async def test_device_id_map(clock, admin_db):
    """Máy dùng id riêng, có bảng map sang mã nhân viên."""
    day = date(2026, 7, 9)
    q = """SELECT c.id AS ref, COALESCE(m.ma_nv, CONCAT('MAY-', c.ma)) AS badge, c.gio AS at FROM public.may_cham_cong c
           LEFT JOIN public.may_map m ON m.id_may = c.ma WHERE c.gio >= %(start)s AND c.gio < %(end)s"""
    admin_db.execute("DROP TABLE IF EXISTS public.may_map")
    admin_db.execute("CREATE TABLE public.may_map(id_may text, ma_nv text)")
    try:
        # NVKD có hai id; id 9 bị gắn cho hai người; id 7 chưa có trong bảng map; id 8 lặp dòng map giống nhau
        admin_db.execute("INSERT INTO public.may_map VALUES ('5',%s),('6',%s),('9',%s),('9',%s),('8',%s),('8',%s)", (NVKD, NVKD, NVKD, NVKD2, NVKD2, NVKD2.lower()))
        admin_db.execute("""INSERT INTO public.may_cham_cong(ma,gio) VALUES ('5','2026-07-09 07:55'),('6','2026-07-09 17:05'),('9','2026-07-09 08:01'),
                            ('7','2026-07-09 08:02'),('8','2026-07-09 08:03')""")
        admin_db.execute("UPDATE public.may_cham_cong SET id = id + 1000")  # khác ref với test trước
        cfg = clock.model_copy(update={"attendance_query": q})
        out = await cli.etl_attendance(cfg, day, day)
        assert (out["extracted"], out["loaded"], out["unmatched_badges"]) == (5, 3, ["MAY-7", f"TRÙNG MAP: {NVKD} / {NVKD2}"])
        got = admin_db.execute("""SELECT e.code, count(*) FROM hr.attendance_punches p JOIN hr.employees e ON e.id=p.employee_id
                                  WHERE p.source='database' AND (p.punched_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date=%s GROUP BY 1 ORDER BY 1""", (day,)).fetchall()
        assert got == [(NVKD, 2), (NVKD2, 1)]
        # Sửa bảng map rồi chạy lại: hai lần chấm còn thiếu được nạp
        admin_db.execute("DELETE FROM public.may_map WHERE id_may='9' AND ma_nv=%s", (NVKD,))
        admin_db.execute("INSERT INTO public.may_map VALUES ('7',%s)", (NVKD2,))
        out = await cli.etl_attendance(cfg, day, day)
        assert (out["loaded"], out["duplicates"], out["unmatched_badges"]) == (2, 3, [])
    finally:
        admin_db.execute("DROP TABLE public.may_map")


async def test_source_errors_are_safe(clock):
    from hrm.domain.context import DomainError
    day = date(2026, 7, 6)
    for change, text in [({"attendance_db_url": "postgresql://u:bimat@127.0.0.1:1/x"}, "Không đọc được"), ({"attendance_query": QUERY.replace("AS badge", "AS b")}, "ba cột"),
                         ({"attendance_query": "DELETE FROM public.may_cham_cong WHERE gio BETWEEN %(start)s AND %(end)s RETURNING id AS ref, ma AS badge, gio AS at"}, "ReadOnly")]:
        with pytest.raises(DomainError, match=text) as e:
            await cli.etl_attendance(clock.model_copy(update=change), day, day)
        assert "bimat" not in str(e.value)
    for change in ({"attendance_query": "SELECT 1"}, {"attendance_db_url": "oracle://x"}, {"attendance_db_url": None}):
        with pytest.raises(ValueError):
            make_source(clock.model_copy(update=change))


async def test_entra_bridge(env, monkeypatch):
    keys = jwt.PyJWKSet.from_dict(json.loads((env.keys / "jwks.json").read_text()))
    monkeypatch.setattr(jwt.PyJWKClient, "get_signing_key_from_jwt", lambda self, token: keys["dev"])
    cfg = Settings(_env_file=None, db_url=env.app_url, public_url="https://hr.test/mcp", issuer=f"https://login.microsoftonline.com/{TENANT}/v2.0", jwks_url="https://login.test/keys",
                   audience=CLIENT, identity_claim="oid", scopes=[f"api://{CLIENT}/access"], entra_bridge=True)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=build_app(cfg)), base_url="https://hr.test") as h:
        prm = (await h.get("/.well-known/oauth-protected-resource/mcp")).json()
        assert prm["authorization_servers"] == ["https://hr.test"] and prm["scopes_supported"] == cfg.scopes
        meta = (await h.get("/.well-known/oauth-authorization-server")).json()
        assert meta["issuer"] == "https://hr.test" and meta["token_endpoint"] == "https://hr.test/oauth/token"
        q = {"client_id": CLIENT, "redirect_uri": "https://claude.ai/api/mcp/auth_callback", "state": "a&b", "code_challenge": "c", "resource": "https://hr.test/mcp"}
        r = await h.get("/oauth/authorize", params=q)
        to = urlsplit(r.headers["location"])
        assert (r.status_code, to.netloc, to.path) == (302, "login.microsoftonline.com", f"/{TENANT}/oauth2/v2.0/authorize")
        assert parse_qs(to.query) == {k: [v] for k, v in q.items() if k != "resource"}
        assert (await h.get("/oauth/authorize", params=q | {"client_id": "khác"})).status_code == 400
        # Token do Entra ký vẫn được kiểm như thường: sai aud hoặc iss thì bị từ chối
        for over in ({"aud": "khác"}, {"iss": "https://hr.test"}):
            t = cli.dev_token(cfg, "x", d=env.keys, **over)
            assert (await h.post("/mcp", json={}, headers={"Authorization": f"Bearer {t}"})).status_code == 401
    with pytest.raises(RuntimeError):
        build_app(cfg.model_copy(update={"issuer": "https://evil.test/v2.0"}))


async def test_entra_bridge_token_forward(env):
    from starlette.applications import Starlette
    from starlette.routing import Route
    seen, routes = [], []

    class Fake:
        def custom_route(self, path, methods):
            return lambda f: routes.append(Route(path, f, methods=methods))

    def entra(request):
        seen.append(request)
        return httpx2.Response(400, json={"error": "invalid_grant"})
    cfg = Settings(_env_file=None, public_url="https://hr.test/mcp", issuer=f"https://login.microsoftonline.com/{TENANT}/v2.0", audience=CLIENT)
    register_entra_bridge(Fake(), cfg, httpx2.MockTransport(entra))
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=Starlette(routes=routes)), base_url="https://hr.test") as h:
        r = await h.post("/oauth/token", data={"grant_type": "authorization_code", "code": "a+b", "client_id": CLIENT, "client_secret": "s", "resource": "https://hr.test/mcp"})
        assert (r.status_code, r.json(), r.headers["cache-control"]) == (400, {"error": "invalid_grant"}, "no-store")
        assert str(seen[0].url) == f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"
        assert parse_qs(seen[0].content.decode()) == {"grant_type": ["authorization_code"], "code": ["a+b"], "client_id": [CLIENT], "client_secret": ["s"]}
        assert (await h.post("/oauth/token", content=b"x" * 40_000)).status_code == 413
