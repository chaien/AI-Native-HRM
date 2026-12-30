"""Màn hình vận hành: chỉ xem, đúng người, không lộ dữ liệu nhân sự."""

import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
import jwt
import psycopg
import pytest

from conftest import ADMIN
from hrm import cli
from hrm.config import Settings
from hrm.integrations.attendance_source import SourceError
from hrm.ops.cloud import CloudMetrics
from hrm.ops.service import agent_token, server_state
from hrm.ops.web import build_ops_app
from hrm.storage.db import migrate

KEY = "khoa-thu-nghiem-dai-hon-ba-muoi-hai-ky-tu"


@pytest.fixture
def ops_cfg(env):
    migrate(ADMIN, None, "hr_ops")
    url = psycopg.conninfo.make_conninfo(ADMIN, user="hr_ops", password="hr_ops")
    return env.cfg.model_copy(update={"ops_db_url": url, "ops_url": "http://localhost:8001", "ops_agent_key": KEY})


@asynccontextmanager
async def browser(cfg, transport=None):
    app = build_ops_app(cfg, transport or httpx2.MockTransport(lambda r: httpx2.Response(200)))
    async with app.router.lifespan_context(app), httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=cfg.ops_url) as h:
        yield h


async def login(h, env, who):
    return await h.post("/login/dev", content=f"token={cli.dev_token(env.cfg, f'demo-{who}', d=env.keys)}")


async def test_only_operator(env, ops_cfg, as_, admin_db):
    async with browser(ops_cfg) as h:
        assert (await h.get("/")).headers["location"] == "/login" and (await h.get("/api/overview")).status_code == 401
        assert "form" in (await h.get("/login")).text
        for who in ("giamdoc", "quyen1", "khong-co"):
            r = await login(h, env, who)
            assert r.status_code == 403 and "set-cookie" not in r.headers
        assert (await h.post("/login/dev", content="token=rac")).status_code == 400
        r = await login(h, env, "vanhanh")
        assert r.status_code == 303 and "HttpOnly" in r.headers["set-cookie"] and "samesite=lax" in r.headers["set-cookie"].lower()
        page = await h.get("/")
        assert page.status_code == 200 and "default-src 'none'" in page.headers["content-security-policy"] and page.headers["cache-control"] == "no-store"
        assert (await h.get("/static/app.js")).status_code == 200 and (await h.get("/api/overview")).status_code == 200
        assert (await h.get("/api/overview", headers={"host": "evil.test"})).status_code == 400
        # Khoá tài khoản: cookie còn hạn cũng hết xem được
        await as_("quyen1")("access_user_status_set", username="vanhanh", status="locked", reason="thử")
        assert (await h.get("/api/overview")).status_code == 403
        await as_("quyen1")("access_user_status_set", username="vanhanh", status="active", reason="thử")
        await h.post("/logout")
        assert (await h.get("/api/overview")).status_code == 401
    log = admin_db.execute("SELECT external_id, outcome FROM hr.audit_log WHERE tool='ops:login' ORDER BY id").fetchall()
    assert log[:4] == [("demo-giamdoc", "denied"), ("demo-quyen1", "denied"), ("demo-khong-co", "denied"), ("demo-vanhanh", "ok")]


async def test_forged_cookie(env, ops_cfg):
    cfg = ops_cfg.model_copy(update={"ops_session_key": KEY})
    good = {"kind": "session", "sub": "demo-vanhanh", "exp": 9999999999, "jti": "x" * 32}
    async with browser(cfg) as h:
        for claims, key, status in ((good, KEY, 200), (good, KEY + "x", 401), (good | {"kind": "login"}, KEY, 401), (good | {"exp": 1}, KEY, 401), (good | {"jti": None}, KEY, 401), (good | {"sub": "demo-nvkd"}, KEY, 403)):
            r = await h.get("/api/overview", headers={"cookie": f"hrm_ops={jwt.encode(claims, key, algorithm='HS256')}"})
            assert r.status_code == status, claims


async def test_content(env, ops_cfg, as_, admin_db):
    hr = as_("hrkd")
    async with browser(ops_cfg) as h:
        await login(h, env, "vanhanh")
        before = (await h.get("/api/overview")).json()["people"]
        today = admin_db.execute("SELECT (now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date").fetchone()[0]
        await hr("employee_create", full_name="Mới Hôm Nay", job_title="NV", unit_code="KD1", hire_date=str(today))
        await hr("employee_create", full_name="Tháng Sau", job_title="NV", unit_code="KD1", hire_date=str(today + timedelta(days=40)))
        await as_("nvkd")("employee_get", employee_code="NV00001", include=["compensation"])
        d = (await h.get("/api/overview")).json()
        p = d["people"]
        assert [p[k] - before[k] for k in ("total", "joined_month", "joining_soon", "added_7d")] == [1, 1, 1, 2]
        assert len(d["joined"]) == 12 and d["joined"][-1]["count"] == p["joined_month"]
        a = {x["username"]: x for x in d["access"]}
        assert a["hrkd"]["calls"] >= 2 and a["hrkd"]["claude"] and not a["hrkd"]["ops"] and a["vanhanh"]["ops"] and a["nvkd"]["name"] == "Phạm Văn Bán"
        # Chỉ có tổng hợp: không lộ mã, tên người trong hồ sơ, đơn vị
        assert set(d) == {"now", "user", "people", "joined", "access", "servers", "mcp_ok", "cloud_error", "issues"}
        assert "Mới Hôm Nay" not in json.dumps(d, ensure_ascii=False) and "NV0000" not in json.dumps(d)
        assert (await h.post("/api/overview")).status_code == 405


async def test_database_role(ops_cfg, admin_db):
    """Chiếm được mật khẩu hr_ops cũng không đọc được dữ liệu nhân sự."""
    def run(*sqls):
        with psycopg.connect(ops_cfg.ops_db_url) as c:
            for q in sqls:
                r = c.execute(q)
            return r.fetchone()
    tables = [t for (t,) in admin_db.execute("SELECT tablename FROM pg_tables WHERE schemaname='hr'")]
    for t in tables:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            run(f"SELECT 1 FROM hr.{t}")
    fns = {f for (f,) in admin_db.execute("SELECT proname FROM pg_proc WHERE pronamespace='hr'::regnamespace AND has_function_privilege('hr_ops', oid, 'EXECUTE') AND prorettype<>'trigger'::regtype")}
    assert fns == {"ops_session", "ops_log_login", "ops_record_metrics", "ops_facts", "ops_end_session", "ops_session_ended"}
    for q in (["SELECT hr.ops_facts()"], ["SELECT * FROM hr.ops_session('demo-giamdoc')", "SELECT hr.ops_facts()"]):
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="ops.view"):
            run(*q)
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN, user="hr_app", password="hr_app")) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT 1 FROM hr.server_metrics")


async def test_agent_metrics(env, ops_cfg, admin_db):
    def send(h, server="may-1", token=None, **over):
        return h.post("/api/metrics", json={"server": server, "cpu": 12.5, "mem": 40, "disk": 91} | over, headers={"authorization": f"Bearer {token or agent_token(KEY, server)}"})
    async with browser(ops_cfg) as h:
        assert (await send(h)).status_code == 204
        for r, code in ((send(h, token="sai"), 401), (send(h, server="may-2", token=agent_token(KEY, "may-1")), 401), (send(h, server="<b>"), 401), (send(h, cpu=101), 400), (send(h, cpu=None), 400),
                        (h.post("/api/metrics", content='{"cpu": NaN, "mem":1, "disk":1, "server":"may-1"}'), 400), (h.post("/api/metrics", content="x" * 3000), 413)):
            assert (await r).status_code == code
        admin_db.execute("INSERT INTO hr.server_metrics VALUES ('may-cu', now()-interval '1 hour', 99, 5, 5), ('may-1', now()-interval '31 days', 1, 1, 1), ('may-bo', now()-interval '8 days', 1, 1, 1)")
        await send(h)
        assert admin_db.execute("SELECT count(*) FROM hr.server_metrics WHERE server='may-1' AND at < now()-interval '30 days'").fetchone()[0] == 0
        await login(h, env, "vanhanh")
        d = (await h.get("/api/overview")).json()
        s = {x["name"]: x for x in d["servers"]}
        assert set(s) == {"may-1", "may-cu"} and s["may-1"]["current"]["disk"] == 91 and s["may-cu"]["peak"]["cpu"] == 99
        titles = [i["title"] for i in d["issues"]]
        assert "may-1: ổ đĩa đã dùng 91%" in titles and "may-cu: không gửi số liệu" in titles
    async with browser(ops_cfg.model_copy(update={"ops_agent_key": None})) as h:
        assert (await send(h)).status_code == 401


def test_server_state():
    now = datetime.fromisoformat("2026-12-27T10:00:00+07:00")
    def lv(cpu=1, mem=1, disk=1, age=0, **k):
        return [x[0] for x in server_state({"last": str(now - timedelta(minutes=age)), "current": {"cpu": cpu, "mem": mem, "disk": disk}, "cpu_15m": cpu} | k, now)]
    assert lv() == [] and lv(cpu=95, mem=95) == ["serious", "serious"] and lv(disk=80) == ["warning"] and lv(disk=96) == ["critical"]
    assert lv(age=6) == ["critical"] and lv(age=60, cloud=True) == [] and lv(disk=None, cloud=True) == []


async def test_failures_are_shown(env, ops_cfg, admin_db, monkeypatch):
    """MCP hỏng, ETL lỗi, database hỏng: trang vẫn trả lời và nói rõ."""
    from hrm.domain.context import DomainError

    def boom(_):
        raise httpx2.ConnectError("x")

    class Broken:
        name = "database"

        async def extract(self, day, roster):
            raise SourceError("Không đọc được database chấm công (OperationalError).")
    monkeypatch.setattr("hrm.integrations.attendance_source.make_source", lambda cfg: Broken())
    with pytest.raises(DomainError):
        await cli.etl_attendance(env.cfg, None, None)
    assert admin_db.execute("SELECT outcome, detail FROM hr.audit_log WHERE tool='cli:etl-attendance' ORDER BY id DESC LIMIT 1").fetchone() == ("error", "Không đọc được database chấm công (OperationalError).")
    async with browser(ops_cfg.model_copy(update={"ops_gcp_project": "p"}), httpx2.MockTransport(boom)) as h:
        await login(h, env, "vanhanh")
        d = (await h.get("/api/overview")).json()
        text = " | ".join(i["title"] for i in d["issues"])
        assert not d["mcp_ok"] and d["issues"][0]["level"] == "critical"
        for t in ("máy chủ MCP", "đồng bộ chấm công gần nhất bị lỗi", "Google Cloud", "lỗi hệ thống"):
            assert t in text
    cfg = ops_cfg.model_copy(update={"ops_session_key": KEY, "ops_db_url": "postgresql://hr_ops:x@127.0.0.1:1/x"})
    async with browser(cfg) as h:
        c = jwt.encode({"kind": "session", "sub": "demo-vanhanh", "exp": 9999999999, "jti": "x" * 32}, KEY, algorithm="HS256")
        r = await h.get("/api/overview", headers={"cookie": f"hrm_ops={c}"})
        assert (r.status_code, r.json()) == (503, {"error": "Không kết nối được database."})


async def test_cloud_metrics():
    calls = []

    def google(r):
        if r.url.host == "metadata.google.internal":
            return httpx2.Response(200, json={"access_token": "t"})
        calls.append(r)
        assert r.headers["authorization"] == "Bearer t"
        def ts(label, name, *v):
            return {"resource": {"labels": {label: name}}, "points": [{"interval": {"endTime": f"2026-12-27T0{i}:00:00Z"}, "value": {"doubleValue": x}} for i, x in enumerate(v)]}
        f = r.url.params["filter"]
        if "run.googleapis.com/container/cpu" in f:   # hai phiên bản của cùng dịch vụ, ở hai trang
            return httpx2.Response(200, json={"timeSeries": [ts("service_name", "hrm", 0.2, 0.3)]} | ({} if "pageToken" in r.url.params else {"nextPageToken": "2"})
                                   if "pageToken" in r.url.params else {"timeSeries": [ts("service_name", "hrm", 0.5, 0.1)], "nextPageToken": "2"})
        if "disk" in f:
            return httpx2.Response(200, json={"timeSeries": [ts("database_id", "p:hrm", 0.856)]})
        return httpx2.Response(200, json={})
    m = CloudMetrics("p", httpx2.MockTransport(google))
    run, sql = sorted(await m.servers(), key=lambda s: s["name"])
    assert run["name"] == "Cloud Run: hrm" and [p["cpu"] for p in run["points"]] == [50, 30] and run["current"] == {"cpu": 30, "mem": None, "disk": None} and run["peak"]["cpu"] == 50
    assert sql["name"] == "Cloud SQL: hrm" and sql["current"]["disk"] == 85.6
    n = len(calls)
    await m.servers()
    assert len(calls) == n == 6  # nhớ tạm 60 giây


async def test_oidc_login(env, ops_cfg, monkeypatch):
    issuer = "https://login.test/v2.0"
    cfg = Settings(_env_file=None, db_url=env.app_url, public_url="https://hr.test/mcp", issuer=issuer, jwks_url="https://login.test/keys", audience="claude-app", identity_claim="oid",
                   ops_url="https://ops.test", ops_db_url=ops_cfg.ops_db_url, ops_client_id="ops-app", ops_client_secret="bi-mat", ops_session_key=KEY)
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", lambda self: json.loads((env.keys / "jwks.json").read_text()))
    claims = {}

    def idp(r):
        if r.url.path.endswith("openid-configuration"):
            return httpx2.Response(200, json={"authorization_endpoint": "https://login.test/authorize", "token_endpoint": "https://login.test/token"})
        if r.url.host == "hr.test":  # màn hình thử gọi máy chủ MCP
            return httpx2.Response(200)
        form = {k: v[0] for k, v in parse_qs(r.content.decode()).items()}
        assert form["client_secret"] == "bi-mat" and len(form["code_verifier"]) > 43 and form["redirect_uri"] == "https://ops.test/auth/callback"
        return httpx2.Response(200, json={"id_token": cli.dev_token(cfg, "x", d=env.keys, **({"iss": issuer, "aud": "ops-app", "oid": "demo-vanhanh"} | claims))})

    async def attempt(**over):
        async with browser(cfg, httpx2.MockTransport(idp)) as h:
            q = {k: v[0] for k, v in parse_qs(urlsplit((await h.get("/login")).headers["location"]).query).items()}
            assert q["code_challenge_method"] == "S256" and q["client_id"] == "ops-app"
            claims.clear()
            claims.update({"nonce": q["nonce"]} | over)
            r = await h.get("/auth/callback", params={"code": "c", "state": over.pop("state", q["state"])})
            return r, (await h.get("/api/overview")).status_code
    r, api = await attempt()
    assert r.status_code == 303 and "__Host-hrm_ops=" in r.headers["set-cookie"] and "Secure" in r.headers["set-cookie"] and api == 200
    # Token cấp cho ứng dụng của Claude không dùng vào đây được
    for bad in ({"nonce": "khac"}, {"aud": "claude-app"}, {"iss": "https://evil.test"}, {"state": "khac"}):
        r, api = await attempt(**bad)
        assert (r.status_code, api) == (400, 401), bad
    r, api = await attempt(oid="demo-nvkd")
    assert (r.status_code, api) == (403, 401)
    async with browser(cfg, httpx2.MockTransport(idp)) as h:
        assert (await h.post("/login/dev", content="token=x")).status_code == 404
    for wrong in ({"ops_url": "http://ops.test"}, {"ops_client_secret": None}, {"ops_session_key": "ngan"}, {"ops_agent_key": "ngan"}, {"jwks_file": env.keys / "jwks.json"}, {"ops_db_url": None}):
        with pytest.raises(RuntimeError):
            build_ops_app(cfg.model_copy(update=wrong))


def test_windows_agent_has_bom():
    """Thiếu BOM thì PowerShell 5.1 có sẵn trên Windows đọc hỏng tiếng Việt."""
    f = Path(__file__).parent.parent / "deploy/agent/hrm_agent.ps1"
    assert f.read_bytes().startswith(b"\xef\xbb\xbf")
