"""Các chốt chặn ở rìa hệ thống: khoá phát triển, loại token, cầu nối Entra, giới hạn tần suất, mã hoá tới database chấm công."""

import base64
import ipaddress
import socket
import ssl
import struct
import threading
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx2
import psycopg
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from starlette.applications import Starlette
from starlette.routing import Route

from conftest import ADMIN, As
from hrm import cli, preflight
from hrm.config import Settings
from hrm.integrations.attendance_source import DatabaseSource, SourceError
from hrm.mcp_layer.auth import JwtVerifier, register_entra_bridge
from hrm.mcp_layer.server import build_app
from hrm.ops.service import issues
from hrm.ops.web import build_ops_app
from hrm.ratelimit import MAX_KEYS, Limiter, client_ip

TENANT, CLIENT = "11111111-2222-3333-4444-555555555555", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
ENTRA = f"https://login.microsoftonline.com/{TENANT}/v2.0"


# ----- 1. Khoá phát triển -----
async def test_dev_key_refused_on_public_url(env):
    for url in ("https://hr.congty.vn/mcp", "http://10.0.0.5:8000/mcp", "http://localhost.evil.test/mcp"):
        with pytest.raises(RuntimeError, match="HR_JWKS_FILE"):
            build_app(env.cfg.model_copy(update={"public_url": url}))
    for url in ("http://localhost:8000/mcp", "http://127.0.0.1:8000/mcp"):
        build_app(env.cfg.model_copy(update={"public_url": url}))


# ----- 2. Loại token -----
async def test_only_access_tokens_with_scope(env):
    entra = Settings(_env_file=None, issuer=ENTRA, audience=CLIENT, identity_claim="oid", jwks_file=env.keys / "jwks.json", scopes=["openid", "https://hr.test/mcp/access"])
    other = env.cfg.model_copy(update={"scopes": ["openid", "hr.use"]})
    plain = env.cfg.model_copy(update={"scopes": []})

    async def ok(cfg, **claims):
        claims = {k: v for k, v in ({"scope": None} | claims).items()}
        return await JwtVerifier(cfg).verify_token(cli.dev_token(cfg, "x", d=env.keys, **claims)) is not None
    assert await ok(entra, scp="access")                          # Entra ghi dạng ngắn
    assert not await ok(entra)                                    # ID token của Entra không có scp
    assert not await ok(entra, scp="User.Read")
    assert not await ok(entra.model_copy(update={"scopes": []}))
    assert await ok(entra.model_copy(update={"scopes": []}), scp="access")
    assert await ok(other, scope="hr.use email") and await ok(other, scp=["hr.use"])
    assert not await ok(other, scope="openid") and not await ok(other, scope="x/hr.use")  # dạng ngắn chỉ dành cho Entra
    assert await ok(plain)
    for bad in ({"typ": "ID"}, {"at_hash": "x"}, {"typ": "Refresh"}):
        assert not await ok(plain, **bad), bad
    rows = list(preflight.token(entra, cli.dev_token(entra, "x", d=env.keys, scope=None)))
    assert rows[-1][0] == "LỖI" and "thiếu scope" in rows[-1][1]


# ----- 3. Cầu nối Entra -----
async def test_bridge_forwards_only_own_login():
    seen, routes = [], []
    fake = SimpleNamespace(custom_route=lambda path, methods: lambda f: routes.append(Route(path, f, methods=methods)))

    def entra(request):
        seen.append(request)
        return httpx2.Response(200, json={})
    register_entra_bridge(fake, Settings(_env_file=None, public_url="https://hr.test/mcp", issuer=ENTRA, audience=CLIENT), httpx2.MockTransport(entra))
    basic = lambda who: {"authorization": "Basic " + base64.b64encode(f"{who}:s".encode()).decode()}
    code, refresh = "grant_type=authorization_code&code=c", "grant_type=refresh_token&refresh_token=r"
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=Starlette(routes=routes)), base_url="https://hr.test",
                                  headers={"content-type": "application/x-www-form-urlencoded"}) as h:
        for body, headers in ((f"{code}&client_id={CLIENT}", {}), (f"{refresh}&client_id={CLIENT}", {}), (code, basic(CLIENT))):
            assert (await h.post("/oauth/token", content=body, headers=headers)).status_code == 200
        assert len(seen) == 3
        for body, headers in ((f"grant_type=password&client_id={CLIENT}&username=a&password=b", {}), (f"grant_type=client_credentials&client_id={CLIENT}", {}),
                              (f"client_id={CLIENT}", {}), (code, {}), (f"{code}&client_id=khac", {}), (code, basic("khac")), (f"{code}&client_id={CLIENT}", basic("khac")),
                              (code, {"authorization": "Basic %%%"}), (code, {"authorization": f"Bearer {CLIENT}"}),
                              (f"{code}&client_id={CLIENT}&client_id=khac", {}), (f"grant_type=password&{code}&client_id={CLIENT}", {})):
            assert (await h.post("/oauth/token", content=body, headers=headers)).status_code in (400, 401), body
        assert len(seen) == 3  # không yêu cầu nào trong số này tới Microsoft


# ----- 4. Giới hạn tần suất -----
def test_limiter_and_client_ip():
    now = [0.0]
    lim = Limiter(2, 60, lambda: now[0])
    assert [lim.hit("a") for _ in range(4)] == ["ok", "ok", "first", "over"] and lim.hit("b") == "ok"
    now[0] = 60
    assert lim.hit("a") == "ok"
    for i in range(MAX_KEYS + 10):
        lim.hit(str(i))
    assert len(lim.counts) <= MAX_KEYS + 1

    def ip(hops, *xff, peer="10.0.0.1"):
        return client_ip({"client": (peer, 1), "headers": [(b"x-forwarded-for", x.encode()) for x in xff]}, hops)
    assert ip(0, "1.1.1.1") == "10.0.0.1"                          # không có proxy: không tin header
    assert ip(1, "6.6.6.6, 1.1.1.1") == "1.1.1.1" == ip(1, "6.6.6.6", "1.1.1.1")  # phần người gọi tự ghi bị bỏ qua
    assert ip(2, "1.1.1.1, 10.0.0.9") == "1.1.1.1" and ip(1) == "10.0.0.1"
    assert ip(0, peer="2001:db8::1") == ip(0, peer="2001:db8::ffff") != ip(0, peer="2001:db8:0:1::1")


async def limited(env, **limits):
    """Một máy chủ MCP riêng với giới hạn thấp."""
    app = build_app(env.cfg.model_copy(update=limits))
    return app, app.router.lifespan_context(app)


async def test_user_limit(env, admin_db):
    app, life = await limited(env, user_per_minute=3)
    async with life:
        fast, other = (As(SimpleNamespace(app=app, cfg=env.cfg, keys=env.keys), w) for w in ("nvkd", "nvkd2"))
        before = admin_db.execute("SELECT coalesce(max(id),0) FROM hr.audit_log").fetchone()[0]
        for _ in range(3):
            assert (await fast("whoami"))["username"] == "nvkd"
        for _ in range(3):
            assert "Gọi quá nhanh" in (await fast("whoami")).error
        assert (await other("whoami"))["username"] == "nvkd2"       # người khác không bị ảnh hưởng
        rows = admin_db.execute("SELECT count(*) FROM hr.audit_log WHERE id > %s AND outcome='denied' AND detail LIKE 'Gọi quá nhanh%%'", (before,)).fetchone()
        assert rows[0] == 1


async def test_ip_limit(env):
    app, life = await limited(env, ip_per_minute=2, login_per_minute=1, proxy_hops=1)
    async with life, httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://testserver") as h:
        async def codes(path, ip, n):
            return [(await h.request("POST" if path == "/mcp" else "GET", path, headers={"x-forwarded-for": f"9.9.9.9, {ip}"})).status_code for _ in range(n)]
        assert await codes("/mcp", "1.1.1.1", 3) == [401, 401, 429]
        assert await codes("/mcp", "2.2.2.2", 1) == [401]
        assert await codes("/healthz", "1.1.1.1", 2) == [200, 429]


def test_many_denials_are_shown():
    f = {"now": "2026-12-29T10:00:00+07:00", "mcp_ok": True, "servers": [], "cloud_error": False,
         "access": [{"name": "A", "denied": 20}, {"name": "B", "denied": 19}, {"name": None, "denied": 30}]}
    titles = [i["title"] for i in issues(f, {"migrations_missing": [], "errors_24h": 0}, attendance=False)]
    assert titles == ["A: bị từ chối 20 lần hôm nay", "Người chưa có tài khoản: bị từ chối 30 lần hôm nay"]


# ----- 5. Mã hoá tới database chấm công -----
@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    """Hai CA; mỗi CA cấp một chứng chỉ cho `localhost`, và CA đầu cấp thêm một cái cho tên khác."""
    d, now, out = tmp_path_factory.mktemp("certs"), datetime.now(UTC), {}

    def make(cn, issuer=None, issuer_key=None, san=None):
        key, name = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
        b = (x509.CertificateBuilder().subject_name(name).issuer_name(issuer.subject if issuer else name).public_key(key.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
             .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True))
        if san:
            b = b.add_extension(x509.SubjectAlternativeName(san), critical=False)
        return b.sign(issuer_key or key, hashes.SHA256()), key

    def save(name, cert, key):
        (d / f"{name}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (d / f"{name}.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        out[name] = d / f"{name}.pem"
    local = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    for ca in ("ca", "ca2"):
        c, k = make(ca)
        save(ca, c, k)
        save(f"{ca}-local", *make("localhost", c, k, local))
        if ca == "ca":
            save("ca-khac", *make("khac.test", c, k, [x509.DNSName("khac.test")]))
    return out


class FakeServer:
    """Nghe trên localhost, bắt tay TLS theo giao thức của SQL Server hoặc MySQL, rồi ghi lại client có gửi thông tin đăng nhập không."""

    def __init__(self, kind, cert):
        self.kind, self.login = kind, None
        self.ctx = None
        if cert:
            self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.ctx.maximum_version = ssl.TLSVersion.TLSv1_2
            self.ctx.load_cert_chain(cert, cert.with_suffix(".key"))
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.sock.settimeout(15)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        try:
            c, _ = self.sock.accept()
            with c:
                c.settimeout(8)
                getattr(self, self.kind)(c)
        except (OSError, struct.error, IndexError):  # client bỏ cuộc: đúng điều các test chờ đợi
            pass

    def need(self, c, n):
        out = b""
        while len(out) < n:
            if not (x := c.recv(n - len(out))):
                raise OSError
            out += x
        return out

    def mssql(self, c):
        def read():
            h = self.need(c, 8)
            return self.need(c, struct.unpack(">H", h[2:4])[0] - 8)

        def send(kind, data):
            c.sendall(struct.pack(">BBHHBB", kind, 1, len(data) + 8, 0, 1, 0) + data)
        read()
        # PRELOGIN: phiên bản, và mã hoá = bắt buộc (3) hoặc không hỗ trợ (2)
        send(4, bytes([0, 0, 11, 0, 6, 1, 0, 17, 0, 1, 255]) + bytes([15, 0, 0, 0, 0, 0]) + bytes([3 if self.ctx else 2]))
        if not self.ctx:
            self.login = c.recv(4096) or None
            return
        inc, out = ssl.MemoryBIO(), ssl.MemoryBIO()
        tls = self.ctx.wrap_bio(inc, out, server_side=True)
        while True:
            try:
                tls.do_handshake()
                break
            except ssl.SSLWantReadError:
                if data := out.read():
                    send(0x12, data)
                inc.write(read())
        send(0x12, out.read())
        while self.login is None:
            try:
                self.login = tls.read(4096)
            except ssl.SSLWantReadError:
                inc.write(c.recv(4096) or self.need(c, 1))

    def mysql(self, c):
        caps = 0x1 | 0x200 | 0x8000 | 0x80000 | (0x800 if self.ctx else 0)
        body = (b"\x0a8.0.0\x00" + struct.pack("<I", 1) + b"a" * 8 + b"\x00" + struct.pack("<H", caps & 0xFFFF) + b"\x21" + struct.pack("<H", 2)
                + struct.pack("<H", caps >> 16) + bytes([21]) + b"\x00" * 10 + b"a" * 12 + b"\x00" + b"mysql_native_password\x00")
        c.sendall(struct.pack("<I", len(body))[:3] + b"\x00" + body)
        h = self.need(c, 4)
        self.need(c, h[0] | h[1] << 8 | h[2] << 16) if self.ctx else None
        self.login = (self.ctx.wrap_socket(c, server_side=True) if self.ctx else c).recv(4096) or None


@pytest.mark.parametrize("kind", ["mssql", "mysql"])
def test_attendance_tls(certs, kind, monkeypatch):
    from hrm.integrations import attendance_source
    monkeypatch.setenv("FREETDSCONF", "")  # trả lại như cũ sau test
    attendance_source._freetds_verify.cache_clear()

    def sends_login(server_cert, tls, ca=None):
        srv = FakeServer(kind, certs[server_cert] if server_cert else None)
        src = DatabaseSource(f"{kind}://u:bimat@localhost:{srv.port}/x", "%(start)s %(end)s", "Asia/Ho_Chi_Minh", tls, ca and certs[ca])
        with pytest.raises(Exception):  # máy chủ giả không bao giờ cho đăng nhập xong
            src._connect()
        srv.thread.join(10)
        return srv.login is not None
    assert sends_login("ca-local", "verify", "ca")                 # đúng CA, đúng tên
    assert not sends_login("ca2-local", "verify", "ca")            # CA lạ
    assert not sends_login("ca-khac", "verify", "ca")              # đúng CA, sai tên máy
    assert not sends_login("ca-local", "verify")                   # CA nội bộ chưa khai báo
    assert not sends_login(None, "verify", "ca") and not sends_login(None, "encrypt")  # máy chủ không mã hoá
    attendance_source._freetds_verify.cache_clear()
    monkeypatch.setenv("FREETDSCONF", "")
    assert sends_login("ca2-local", "encrypt")                     # mã hoá, không kiểm máy chủ


async def test_attendance_tls_postgres(certs, env, admin_db):
    if admin_db.execute("SHOW ssl").fetchone()[0] != "on":
        pytest.skip("PostgreSQL test không bật ssl")
    src = lambda tls, ca=None: DatabaseSource(ADMIN, "SELECT %(start)s::text AS ref, 'a' AS badge, %(end)s::timestamp AS at", "Asia/Ho_Chi_Minh", tls, ca)
    c = src("encrypt")._connect()
    assert c.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone()[0]
    c.close()
    for ca in (None, certs["ca"]):
        with pytest.raises(psycopg.OperationalError):
            src("verify", ca)._connect()
    with pytest.raises(SourceError, match="HR_ATTENDANCE_CA_FILE"):
        await src("verify", certs["ca"].with_name("khong-co.pem")).extract(date(2026, 7, 6), [])


def test_attendance_tls_is_default():
    assert Settings(_env_file=None).attendance_tls == "verify"


# ----- 6. HSTS -----
async def test_hsts_only_on_https(env):
    for url, want in (("https://hr.test/mcp", "max-age=31536000"), ("http://testserver/mcp", None)):
        cfg = env.cfg.model_copy(update={"public_url": url, "jwks_file": None, "jwks_url": "https://login.test/keys"})
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=build_app(cfg)), base_url=url.removesuffix("/mcp")) as h:
            for path in ("/mcp", "/khong-co"):  # cả phản hồi lỗi
                assert (await h.get(path)).headers.get("strict-transport-security") == want


# ----- 7. Đăng xuất màn hình vận hành -----
async def test_logout_kills_copied_cookie(env, admin_db):
    admin_db.execute("ALTER ROLE hr_ops PASSWORD 'hr_ops'")
    cfg = env.cfg.model_copy(update={"ops_url": "http://testserver", "ops_db_url": psycopg.conninfo.make_conninfo(ADMIN, user="hr_ops", password="hr_ops")})
    app = build_ops_app(cfg)
    async with app.router.lifespan_context(app):
        def client(**kw):
            return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://testserver", **kw)

        async def login(h):
            assert (await h.post("/login/dev", content=f"token={cli.dev_token(env.cfg, 'demo-vanhanh', d=env.keys)}")).status_code == 303
            return {"cookie": f"hrm_ops={h.cookies['hrm_ops']}"}
        async with client() as a, client() as b, client() as thief:
            stolen, other = await login(a), await login(b)
            assert (await thief.get("/api/overview", headers=stolen)).status_code == 200
            assert (await a.post("/logout")).status_code == 200
            assert (await thief.get("/api/overview", headers=stolen)).status_code == 401
            assert (await thief.get("/api/overview", headers=other)).status_code == 200    # phiên khác của cùng người vẫn dùng được
            assert (await thief.post("/logout")).status_code == 200                         # chưa đăng nhập: không lỗi
    down = build_ops_app(cfg.model_copy(update={"ops_db_url": "postgresql://hr_ops:x@127.0.0.1:1/x"}))
    async with down.router.lifespan_context(down), httpx2.AsyncClient(transport=httpx2.ASGITransport(app=down), base_url="http://testserver") as h:
        assert (await h.post("/logout")).status_code == 200


# ----- 8. Thời hạn lưu dữ liệu cá nhân -----
async def test_retention(env, as_, admin_db):
    cfg = env.cfg.model_copy(update={"db_admin_url": ADMIN, "retention_days": 90})
    nv, boss = as_("nvkd"), as_("giamdoc")

    async def ask(acct):
        return (await nv("employee_identity_propose", employee_code="NV00003", bank_account=acct, reason="đổi tài khoản"))["request_id"]
    old, fresh, waiting, dropped = [await ask(f"99990000{i}") for i in range(4)]
    for r in (old, fresh):
        assert (await boss("change_request_decide", request_id=r, decision="approve"))["status"] == "approved"
    await nv("change_request_cancel", request_id=dropped)
    # Lùi ngày: tắt trigger vì nội dung yêu cầu là bất biến
    admin_db.execute("ALTER TABLE hr.change_requests DISABLE TRIGGER USER")
    admin_db.execute("UPDATE hr.change_requests SET requested_at=now()-interval '100 days', decided_at=decided_at-interval '91 days' WHERE id=ANY(%s)", ([old, waiting, dropped],))
    admin_db.execute("ALTER TABLE hr.change_requests ENABLE TRIGGER USER")
    payload = lambda r: admin_db.execute("SELECT payload FROM hr.change_requests WHERE id=%s", (r,)).fetchone()[0]

    assert cli.purge(cfg, apply=False) == {"identity_update": 2} and payload(old)["bank_account"]      # chỉ đếm
    assert cli.purge(cfg, apply=True) == {"identity_update": 2} and cli.purge(cfg, apply=True) == {}
    assert list(payload(old)) == list(payload(dropped)) == ["redacted_on"]
    assert payload(fresh)["bank_account"] == "999900001" and payload(waiting)["bank_account"] == "999900002"
    d = await boss("change_request_get", request_id=old)
    assert d["proposed"] is None and "đã được xoá" in d["note"] and d["decided_by"] and d["requested_by"]
    assert (await nv("employee_get", include=["identity"]))["identity"]["bank_account"] == "999900001"   # hồ sơ không đổi
    assert admin_db.execute("SELECT args->>'days' FROM hr.audit_log WHERE tool='cli:purge'").fetchall() == [("90",)] * 2

    # Danh sách nhập hàng loạt đã xoá: xem lại không lỗi hệ thống
    bulk = admin_db.execute("""INSERT INTO hr.change_requests(kind,summary,payload,reason,status,requested_by,decided_by,decided_at)
        SELECT 'employee_import','Nhập 1 hồ sơ','{"redacted_on":"2026-01-01"}','thử','rejected',a.id,b.id,now() FROM hr.users a, hr.users b
        WHERE a.username='hrkd' AND b.username='giamdoc' RETURNING id""").fetchone()[0]
    assert (await boss("change_request_get", request_id=bulk))["proposed"] is None
    assert "đã được xoá" in (await boss("import_rows", kind="employees", request_id=bulk)).error

    with pytest.raises(SystemExit):
        cli.purge(cfg.model_copy(update={"retention_days": None}), apply=True)
    with pytest.raises(psycopg.Error, match="30 ngày"):
        cli.purge(cfg.model_copy(update={"retention_days": 5}), apply=True)
    # Chốt chặn trong database: ứng dụng không gọi được, và kể cả chủ schema cũng không sửa nội dung thành thứ khác
    with psycopg.connect(env.app_url) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM hr.purge_personal_data(90, true)")
    for change in ("payload='{}'", "payload='{\"redacted_on\":1,\"bank_account\":\"1\"}'", "payload='{\"redacted_on\":1}', summary='khác'"):
        with psycopg.connect(ADMIN) as c, pytest.raises(psycopg.errors.InsufficientPrivilege, match="bất biến"):
            c.execute("SET ROLE hr_owner")
            c.execute(f"UPDATE hr.change_requests SET {change} WHERE id=%s", (fresh,))
    with psycopg.connect(ADMIN) as c, pytest.raises(psycopg.errors.InsufficientPrivilege, match="bất biến"):
        c.execute("SET ROLE hr_owner")
        c.execute("UPDATE hr.change_requests SET payload='{\"redacted_on\":1}' WHERE id=%s", (waiting,))
