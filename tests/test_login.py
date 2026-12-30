"""Trang đăng nhập bằng tên và mật khẩu, phiên làm việc, và tiện ích trên máy người dùng."""

import asyncio
import base64
import hashlib
import json
import re
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
import psycopg
import pytest
from conftest import ADMIN, As

from hrm import cli
from hrm.config import Settings
from hrm.login.directory import Directory, DirectoryDown, PasswordExpired, sid_text
from hrm.login.passwords import hash_password, verify_password, weakness
from hrm.login.web import build_login_app, login_name
from hrm.mcp_layer.auth import JwtVerifier
from hrm.mcp_layer.server import INSTRUCTIONS
from hrm.storage.db import migrate

SID = "S-1-5-21-248952568-4208043313-2923545584-1103"
EXT = Path(__file__).parents[1] / "deploy/windows/extension/server"
VERIFIER = "v" * 43
GOOD = {"client_id": "hrm-desktop", "response_type": "code", "redirect_uri": "http://127.0.0.1:51234/callback", "state": "s" * 32, "code_challenge_method": "S256",
        "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()}
ORIGIN = {"origin": "https://login.test"}


class FakeAD:
    enabled = True

    def verify(self, login, password):
        if login == "down":
            raise DirectoryDown("LDAPSocketOpenError")
        if login == "cu":
            raise PasswordExpired
        return SID if (login, password) == ("an", "mat-khau-windows") else None

    def active(self, sid):
        return self.enabled


@pytest.fixture
def cfg(env, admin_db):
    migrate(ADMIN, None, None, "hr_auth")
    admin_db.execute("DELETE FROM hr.login_throttle")
    return env.cfg.model_copy(update={"public_url": "https://hrm.test/mcp", "issuer": "https://login.test", "scopes": ["hrm"], "auth_local": True,
                                      "auth_key_file": env.keys / "private.pem", "auth_db_url": psycopg.conninfo.make_conninfo(ADMIN, user="hr_auth", password="hr_auth")})


@asynccontextmanager
async def site(cfg, ad=None):
    app = build_login_app(cfg, ad or FakeAD())
    async with app.router.lifespan_context(app), httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="https://login.test", headers=ORIGIN) as h:
        yield h


async def sign_in(h, login, password, method="ad", **over):
    return await h.post("/login", data=GOOD | {"login": login, "password": password, "method": method} | over)


async def redeem(h, r, **over):
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    return await h.post("/token", data={"client_id": "hrm-desktop", "grant_type": "authorization_code", "code": code, "code_verifier": VERIFIER, "redirect_uri": GOOD["redirect_uri"]} | over)


def renew(h, refresh):
    return h.post("/token", data={"client_id": "hrm-desktop", "grant_type": "refresh_token", "refresh_token": refresh})


async def test_windows_account_gets_token_mcp_accepts(env, cfg, admin_db, tmp_path):
    async with site(cfg) as h:
        r = await sign_in(h, "NOR\\An", "mat-khau-windows")
        assert r.status_code == 303 and r.headers["location"].startswith(GOOD["redirect_uri"] + "?code=") and f"state={GOOD['state']}" in r.headers["location"]
        t = (await redeem(h, r)).json()
        assert (await redeem(h, r)).status_code == 400, "mã chỉ dùng một lần"
        keys = await h.get("/jwks")
    assert set(keys.json()["keys"][0]) <= {"kty", "key_ops", "n", "e", "kid", "alg", "use"}, "không được lộ phần riêng của khoá"
    (tmp_path / "jwks.json").write_text(keys.text)
    a = await JwtVerifier(cfg.model_copy(update={"jwks_file": tmp_path / "jwks.json"})).verify_token(t["access_token"])
    assert a.subject == SID and a.scopes == ["hrm"]
    log = admin_db.execute("SELECT external_id, args::text, outcome FROM hr.audit_log WHERE tool='auth:login' ORDER BY id DESC LIMIT 1").fetchone()
    assert log[0] == SID and log[2] == "ok" and "mat-khau" not in log[1]
    assert t["refresh_token"] not in str(admin_db.execute("SELECT * FROM hr.auth_sessions").fetchall())


async def test_code_is_bound_to_the_extension(cfg):
    async with site(cfg) as h:
        for over in ({"code_verifier": "x" * 43}, {"redirect_uri": "http://127.0.0.1:51235/callback"}, {"client_id": "khac"}):
            assert (await redeem(h, await sign_in(h, "an", "mat-khau-windows"), **over)).status_code == 400
        for bad in ("https://ke-xau.test/callback", "http://127.0.0.1.ke-xau.test:5000/callback", "http://127.0.0.1:51234@ke-xau.test/callback", "http://127.0.0.1:99999/callback", GOOD["redirect_uri"] + "\n"):
            assert (await h.get("/login", params=GOOD | {"redirect_uri": bad})).status_code == 400
            assert "location" not in (await sign_in(h, "an", "mat-khau-windows", redirect_uri=bad)).headers
        assert (await h.get("/login")).status_code == 400
        r = await h.post("/login", data=GOOD | {"login": "an", "password": "mat-khau-windows", "method": "ad"}, headers={"origin": "https://khac.test"})
        assert r.status_code == 400 and "location" not in r.headers


async def test_wrong_password_and_lockout(cfg, admin_db):
    async with site(cfg) as h:
        r = await sign_in(h, "an", "sai")
        assert r.status_code == 401 and "Sai tên đăng nhập hoặc mật khẩu" in r.text and 'value="sai"' not in r.text
        assert "Sai tên đăng nhập hoặc mật khẩu" in (await sign_in(h, "khong-co", "sai")).text
        assert "&quot;&gt;&lt;script" in (await sign_in(h, '"><script>', "x")).text
        # Đổi cách viết tên hay gửi cùng lúc đều không thêm lượt
        await asyncio.gather(*(sign_in(h, n, "sai") for n in ("NOR\\an", "an@nor.local", "AN", "an")))
        r = await sign_in(h, "an", "mat-khau-windows")
        assert r.status_code == 401 and "15 phút" in r.text
        assert "hết hạn" in (await sign_in(h, "cu", "dung")).text
        assert (await sign_in(h, "down", "x")).status_code == 503
    assert admin_db.execute("SELECT count(*) FROM hr.audit_log WHERE tool='auth:login' AND detail LIKE 'Sai quá%'").fetchone()[0] == 1


async def test_session_rotation_and_revocation(cfg):
    ad = FakeAD()
    async with site(cfg, ad) as h:
        first = (await redeem(h, await sign_in(h, "an", "mat-khau-windows"))).json()["refresh_token"]
        second = (await renew(h, first)).json()["refresh_token"]
        assert (await renew(h, first)).status_code == 400
        assert (await renew(h, second)).status_code == 400, "khoá cũ bị dùng lại thì huỷ cả phiên"
        t = (await redeem(h, await sign_in(h, "an", "mat-khau-windows"))).json()["refresh_token"]
        ad.enabled = False
        assert (await renew(h, t)).status_code == 400
        ad.enabled = True
        t = (await redeem(h, await sign_in(h, "an", "mat-khau-windows"))).json()["refresh_token"]
        assert (await h.post("/logout", data={"refresh_token": t})).status_code == 204
        assert (await renew(h, t)).status_code == 400


async def test_hrm_account(env, cfg, admin_db):
    admin_db.execute("UPDATE hr.users SET external_id='local:ban.pv' WHERE username='nvkd'")
    with pytest.raises(SystemExit):
        cli.set_password(ADMIN, "khong-co")
    temp, new = cli.set_password(ADMIN, "ban.pv"), "một câu dài dễ nhớ"
    async with site(cfg) as h:
        r = await sign_in(h, "ban.pv", temp, "local")
        assert "Đổi mật khẩu" in r.text and "location" not in r.headers, "mật khẩu tạm không vào thẳng được"
        assert (await sign_in(h, "ban.pv", temp, "ad")).status_code == 401, "hai loại tài khoản không lẫn nhau"

        async def change(old, new, again=None):
            return await h.post("/password", data=GOOD | {"login": "ban.pv", "password": old, "new": new, "again": again or new})
        for bad in (("ngắn", None), (new, "khác hẳn nhau luôn"), ("ban.pv-2026-abc", None), (temp, None), ("a" * 20, None)):
            assert (await change(temp, *bad)).status_code == 400
        r = await change(temp, new)
        assert r.status_code == 303
        t = (await redeem(h, r)).json()
        assert (await sign_in(h, "ban.pv", temp, "local")).status_code == 401
        assert (await renew(h, t["refresh_token"])).status_code == 200
        t = (await redeem(h, await sign_in(h, "ban.pv", new, "local"))).json()
        cli.set_password(ADMIN, "ban.pv")
        assert (await renew(h, t["refresh_token"])).status_code == 400, "cấp lại mật khẩu thì phiên cũ dừng"
        temp = cli.set_password(ADMIN, "ban.pv")
        admin_db.execute("UPDATE hr.local_credentials SET expires_at = now() - interval '1 second'")
        assert (await sign_in(h, "ban.pv", temp, "local")).status_code == 401

    class Local(As):
        def http(self, token=None):
            return super().http(cli.dev_token(self.env.cfg, self.who, d=self.env.keys))
    assert (await Local(env, "local:ban.pv")("whoami"))["username"] == "nvkd"


def test_database_roles_cannot_read_credentials(env, cfg):
    for url in (env.app_url, cfg.auth_db_url):
        for table in ("local_credentials", "auth_sessions", "login_throttle"):
            with psycopg.connect(url) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(f"SELECT * FROM hr.{table}")
    with psycopg.connect(cfg.auth_db_url) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM hr.employees")
    with psycopg.connect(env.app_url) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM hr.auth_local('ban.pv')")


async def test_local_account_name_is_checked(as_):
    admin = as_("quyen1")
    args = {"username": "moi", "display_name": "Mới", "reason": "Người mới"}
    assert "local:" in (await admin("access_user_create_propose", external_id="local:Tên Có Dấu", **args)).error
    assert (await admin("access_user_create_propose", external_id="LOCAL:Moi.nv", **args))["status"] == "pending"


async def test_only_enabled_methods(cfg):
    async with site(cfg.model_copy(update={"auth_local": False})) as h:
        r = await h.get("/login", params=GOOD)
        assert r.status_code == 200 and 'type="radio"' not in r.text and "frame-ancestors 'none'" in r.headers["content-security-policy"]
        assert (await h.get("/password")).status_code == 404 and (await sign_in(h, "x", "y", "local")).status_code == 401
    for change in ({"issuer": "http://login.test"}, {"auth_key_file": None}, {"auth_db_url": None}, {"auth_local": False}):
        with pytest.raises(RuntimeError):
            build_login_app(cfg.model_copy(update=change))
    with pytest.raises(RuntimeError):
        Directory("ldap://dc1.test", "u", "p", "DC=test", None)


def test_http_only_on_this_machine(tmp_path):
    cli.dev_keygen(tmp_path)
    ok = Settings(_env_file=None, issuer="http://127.0.0.1:18002", public_url="http://localhost:18010/mcp", auth_local=True,
                  auth_key_file=tmp_path / "private.pem", auth_db_url="postgresql://hr_auth:x@127.0.0.1:1/x")
    build_login_app(ok)
    for bad in ("http://login.test", "http://127.0.0.1.ke-xau.test", "http://127.0.0.1:80@ke-xau.test", "http://192.168.1.5:18002", "ftp://localhost", ""):
        for field in ("issuer", "public_url"):
            with pytest.raises(RuntimeError, match="https"):
                build_login_app(ok.model_copy(update={field: bad}))


def test_small_parts():
    h = hash_password("mật khẩu đúng")
    assert verify_password("mật khẩu đúng", h) and not verify_password("mật khẩu sai", h) and not verify_password("x", None)
    assert weakness("một câu dài dễ nhớ", "an") is None
    assert [login_name(x) for x in (" NOR\\An ", "an@nor.local", "an)(cn=*", "án", "")] == ["an", "an", "", "", ""]
    assert sid_text(bytes.fromhex("010500000000000515000000f8b6d60e31a5d1faf0c341ae4f040000")) == SID
    assert Directory("ldaps://dc1.test", "u", "p", "DC=test", None).verify("an", "") is None  # không được nối tới AD


def test_extension_carries_server_instructions():
    assert (EXT / "instructions.txt").read_text(encoding="utf-8").startswith(INSTRUCTIONS)


@pytest.mark.skipif(not shutil.which("node") or not shutil.which("curl"), reason="cần Node và curl")
def test_extension_before_login():
    """Chưa đăng nhập: chỉ dùng được hrm_login, không mở trình duyệt, tool khác báo cần đăng nhập."""
    def run(url, *msgs):
        return subprocess.run([shutil.which("node"), str(EXT / "index.js")], env={"PATH": "/usr/bin:/bin", "HRM_URL": url, "HRM_AUTH_URL": "https://127.0.0.1:9"},
                              input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True, timeout=20)
    r = run("https://127.0.0.1:9/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "whoami", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "hrm_read", "arguments": {"tool": "whoami"}}})
    out = {m["id"]: m["result"] for m in map(json.loads, r.stdout.splitlines())}
    assert out[1]["protocolVersion"] == "2025-06-18" and "mật khẩu" in out[1]["instructions"]
    assert [t["name"] for t in out[2]["tools"]] == ["hrm_login", "hrm_tools", "hrm_read", "hrm_write"] and out[2]["tools"][0]["inputSchema"]["properties"] == {}
    for i in (3, 4):
        assert out[i]["isError"] and "hrm_login" in out[i]["content"][0]["text"]
    r = run("http://hrm.test/mcp")
    assert r.returncode == 1 and re.search("https", r.stderr) and not r.stdout
