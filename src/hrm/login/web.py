"""Trang đăng nhập và điểm phát token.

Theo OAuth authorization code + PKCE: tiện ích trên máy người dùng mở /login trong trình duyệt; đăng nhập đúng thì trình duyệt mang
mã một lần về địa chỉ 127.0.0.1 của tiện ích, tiện ích đổi mã lấy token. Mật khẩu không đi qua Claude hay tiện ích.
"""

import base64
import hashlib
import json
import logging
import re
import secrets
import time
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, urlencode, urlsplit

import anyio
import jwt
import psycopg
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg_pool import PoolTimeout
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from hrm.config import Settings, secure_url
from hrm.headers import ExtraHeaders, hsts
from hrm.ratelimit import IpLimit
from hrm.storage.db import make_pool

from .directory import Directory, DirectoryDown, PasswordExpired
from .passwords import MIN, hash_password, verify_password, weakness

log = logging.getLogger(__name__)
CLIENT = "hrm-desktop"
TOKEN_SECONDS = 600
CSS = Path(__file__).parent / "login.css"
# form-action có 127.0.0.1 vì sau khi gửi form, trình duyệt được chuyển về tiện ích
HEADERS = [(b"content-security-policy", b"default-src 'none'; style-src 'self'; form-action 'self' http://127.0.0.1:*; base-uri 'none'; frame-ancestors 'none'"),
           (b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"), (b"referrer-policy", b"same-origin"), (b"cache-control", b"no-store")]
WRONG = "Sai tên đăng nhập hoặc mật khẩu."
METHODS = {"ad": "Tài khoản Windows của công ty", "local": "Tài khoản riêng của HRM"}


class Accounts(Protocol):
    def verify(self, login: str, password: str) -> str | None: ...
    def active(self, sid: str) -> bool: ...


class Refused(Exception):
    """Thông báo an toàn để hiện trên trang."""


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def load_key(path: Path | None) -> tuple[rsa.RSAPrivateKey, dict]:
    if not path or not path.is_file():
        raise RuntimeError("Cần HR_AUTH_KEY_FILE: khoá RSA riêng (PEM) để ký token.")
    key = serialization.load_pem_private_key(path.read_bytes(), None)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise RuntimeError("HR_AUTH_KEY_FILE phải là khoá RSA từ 2048 bit.")
    h = hashes.Hash(hashes.SHA256())
    h.update(key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))
    return key, json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())) | {"kid": h.finalize().hex()[:16], "alg": "RS256", "use": "sig"}


def login_name(text: str) -> str:
    """NOR\\an, an@nor.local và an là một người, để không ai có thêm lượt thử bằng cách đổi cách viết."""
    name = text.strip().lower().rpartition("\\")[2].partition("@")[0]
    return name if re.fullmatch(r"[a-z0-9._-]{1,64}", name) else ""


def oauth_params(q: dict[str, str]) -> dict[str, str] | None:
    """Tham số do tiện ích gửi. Mã đăng nhập chỉ được trả về chính máy đang mở trang."""
    m = re.fullmatch(r"http://127\.0\.0\.1:(\d{4,5})/callback", q.get("redirect_uri", ""))
    ok = (m and int(m[1]) <= 65535 and q.get("client_id") == CLIENT and q.get("response_type") == "code" and q.get("code_challenge_method") == "S256"
          and re.fullmatch(r"[\w-]{43}", q.get("code_challenge", ""), re.ASCII) and re.fullmatch(r"[\w-]{16,128}", q.get("state", ""), re.ASCII))
    return {k: q[k] for k in ("client_id", "response_type", "redirect_uri", "code_challenge", "code_challenge_method", "state")} if ok else None


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(f'<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{title}</title>'
                        f'<link rel="stylesheet" href="/login.css"><main><p class="brand">Hệ thống nhân sự</p><h1>{title}</h1>{body}</main></html>', status)


def build_login_app(cfg: Settings, directory: Accounts | None = None) -> Starlette:
    u = urlsplit(cfg.issuer)
    if not secure_url(cfg.issuer) or not secure_url(cfg.public_url):
        raise RuntimeError("HR_ISSUER (địa chỉ của trang đăng nhập) và HR_PUBLIC_URL phải là https (http chỉ dùng được với localhost).")
    key, jwk = load_key(cfg.auth_key_file)
    if not cfg.auth_db_url:
        raise RuntimeError("Cần HR_AUTH_DB_URL (tài khoản hr_auth).")
    if directory is None and cfg.auth_ldap_url:
        if not (cfg.auth_ldap_user and cfg.auth_ldap_password and cfg.auth_ldap_base):
            raise RuntimeError("Cần đủ HR_AUTH_LDAP_USER, _LDAP_PASSWORD và _LDAP_BASE.")
        directory = Directory(cfg.auth_ldap_url, cfg.auth_ldap_user, cfg.auth_ldap_password, cfg.auth_ldap_base, cfg.auth_ca_file)
    methods = [m for m, on in (("ad", directory), ("local", cfg.auth_local)) if on]
    if not methods:
        raise RuntimeError("Cần bật ít nhất một loại tài khoản: HR_AUTH_LDAP_URL hoặc HR_AUTH_LOCAL=true.")
    origin = f"{u.scheme}://{u.netloc}"
    pool = make_pool(cfg.auth_db_url, cfg.timezone)
    hashing = anyio.CapacityLimiter(4)  # mỗi lần băm tốn 64 MB

    async def db(query: str, *args) -> list[dict]:
        async with pool.connection(timeout=5) as c:
            cur = await c.execute(query, args)
            return await cur.fetchall()

    # ----- Kiểm mật khẩu -----
    async def check(method: str, login: str, password: str, event: str = "login") -> tuple[str, dict | None]:
        """(subject, bản ghi mật khẩu HRM). Sai thì Refused; mọi lần thử đều được đếm trước khi kiểm."""
        if method not in methods or not login or not password:
            raise Refused(WRONG)
        if not (await db("SELECT hr.auth_try(%s,%s) AS ok", method, login))[0]["ok"]:
            raise Refused("Sai quá nhiều lần. Hãy chờ 15 phút rồi thử lại.")
        cred = None
        if method == "ad":
            try:
                subject = await anyio.to_thread.run_sync(directory.verify, login, password)
            except PasswordExpired:
                raise Refused("Mật khẩu Windows đã hết hạn hoặc phải đổi. Hãy đổi trên máy tính công ty (Ctrl+Alt+Del) rồi thử lại.") from None
        else:
            cred = next(iter(await db("SELECT * FROM hr.auth_local(%s)", login)), None)
            ok = await anyio.to_thread.run_sync(verify_password, password, cred and cred["password_hash"], limiter=hashing)
            subject = f"local:{login}" if ok else None
        await db("SELECT hr.auth_result(%s,%s,%s,%s)", method, login, subject, event)
        if not subject:
            raise Refused(WRONG)
        return subject, cred

    # ----- Trang -----
    def hidden(params: dict[str, str] | None) -> str:
        return "".join(f'<input type="hidden" name="{k}" value="{escape(v)}">' for k, v in (params or {}).items())

    def error(text: str | None) -> str:
        return f'<p class="error" role="alert">{escape(text)}</p>' if text else ""

    def login_page(params: dict[str, str], login: str = "", method: str = "", text: str | None = None) -> Response:
        method = method if method in methods else methods[0]
        if len(methods) > 1:
            choice = "<fieldset><legend>Loại tài khoản</legend>" + "".join(
                f'<label class="radio"><input type="radio" name="method" value="{m}"{" checked" if m == method else ""}> {METHODS[m]}</label>' for m in methods) + "</fieldset>"
        else:
            choice = f'<input type="hidden" name="method" value="{method}"><p class="hint">{METHODS[method]}</p>'
        change = f'<p class="hint"><a href="/password?{escape(urlencode(params))}">Đổi mật khẩu tài khoản HRM</a></p>' if "local" in methods else ""
        return page("Đăng nhập", f'''{error(text)}<form method="post" action="/login">{hidden(params)}{choice}
<label>Tên đăng nhập<input name="login" value="{escape(login)}" autocomplete="username" autocapitalize="none" spellcheck="false" maxlength="128" required autofocus></label>
<label>Mật khẩu<input name="password" type="password" autocomplete="current-password" maxlength="256" required></label>
<button>Đăng nhập</button></form>{change}''', 401 if text else 200)

    def password_page(params: dict[str, str] | None, login: str = "", text: str | None = None, first: bool = False) -> Response:
        why = '<p>Bạn đang dùng mật khẩu tạm. Hãy đặt mật khẩu của riêng bạn để tiếp tục.</p>' if first else ""
        return page("Đổi mật khẩu HRM", f'''{why}{error(text)}<form method="post" action="/password">{hidden(params)}
<label>Tên đăng nhập<input name="login" value="{escape(login)}" autocomplete="username" autocapitalize="none" spellcheck="false" maxlength="128" required></label>
<label>{"Mật khẩu tạm" if first else "Mật khẩu hiện tại"}<input name="password" type="password" autocomplete="current-password" maxlength="256" required></label>
<label>Mật khẩu mới<input name="new" type="password" autocomplete="new-password" minlength="{MIN}" maxlength="128" required aria-describedby="rule"></label>
<label>Nhập lại mật khẩu mới<input name="again" type="password" autocomplete="new-password" minlength="{MIN}" maxlength="128" required></label>
<p class="hint" id="rule">Từ {MIN} ký tự, không chứa tên đăng nhập. Một câu dài dễ nhớ là tốt nhất.</p>
<button>Đổi mật khẩu</button></form>''', 400 if text else 200)

    NO_PARAMS = page("Mở từ Claude", '<p>Trang này do Claude Desktop mở. Trong Claude, hãy nói <b>"đăng nhập hệ thống nhân sự"</b>.</p>', 400)

    async def finish(params: dict[str, str], subject: str, method: str) -> Response:
        code = secrets.token_urlsafe(32)
        await db("SELECT hr.auth_open(%s,%s,%s,%s,%s)", subject, method, digest(code), params["code_challenge"], params["redirect_uri"])
        return RedirectResponse(f"{params['redirect_uri']}?{urlencode({'code': code, 'state': params['state']})}", 303)

    async def form(request: Request) -> dict[str, str]:
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > 8192:
                return {}
        return {k: v[0] for k, v in parse_qs(body.decode(errors="replace"), keep_blank_values=True).items() if len(v) == 1}

    async def login(request: Request) -> Response:
        if request.method != "POST":
            params = oauth_params(dict(request.query_params))
            return login_page(params) if params else NO_PARAMS
        if request.headers.get("origin") != origin:  # form gửi từ trang khác
            return NO_PARAMS
        f = await form(request)
        if not (params := oauth_params(f)):
            return NO_PARAMS
        name, method = login_name(f.get("login", "")), f.get("method", "")
        try:
            subject, cred = await check(method, name, f.get("password", ""))
        except Refused as e:
            return login_page(params, f.get("login", "")[:128], method, str(e))
        if cred and cred["temporary"]:
            return password_page(params, name, first=True)
        return await finish(params, subject, method)

    async def password(request: Request) -> Response:
        if "local" not in methods:
            return Response(status_code=404)
        if request.method != "POST":
            return password_page(oauth_params(dict(request.query_params)))
        if request.headers.get("origin") != origin:
            return NO_PARAMS
        f = await form(request)
        params, name, new = oauth_params(f), login_name(f.get("login", "")), f.get("new", "")
        try:
            if new != f.get("again"):
                raise Refused("Hai lần nhập mật khẩu mới không giống nhau.")
            if why := weakness(new, name):
                raise Refused(why)
            if new == f.get("password"):
                raise Refused("Mật khẩu mới phải khác mật khẩu hiện tại.")
            subject, cred = await check("local", name, f.get("password", ""), "password")
            hashed = await anyio.to_thread.run_sync(hash_password, new, limiter=hashing)
            if not (await db("SELECT hr.auth_set_password(%s,%s,%s) AS ok", name, cred["password_hash"], hashed))[0]["ok"]:
                raise Refused("Mật khẩu vừa được đổi ở nơi khác. Hãy thử lại.")
        except Refused as e:
            return password_page(params, name, str(e))
        return await finish(params, subject, "local") if params else page("Đã đổi mật khẩu", "<p>Lần đăng nhập sau hãy dùng mật khẩu mới.</p>")

    # ----- Token -----
    def grant(subject: str, refresh: str) -> JSONResponse:
        now = int(time.time())
        claims = {"iss": cfg.issuer, "aud": cfg.token_audience, "sub": subject, "iat": now, "exp": now + TOKEN_SECONDS, "client_id": CLIENT, "scope": " ".join(cfg.scopes)}
        return JSONResponse({"access_token": jwt.encode(claims, key, algorithm="RS256", headers={"kid": jwk["kid"]}), "token_type": "Bearer",
                             "expires_in": TOKEN_SECONDS, "refresh_token": refresh})

    async def token(request: Request) -> Response:
        f = await form(request)
        bad, fresh = JSONResponse({"error": "invalid_grant"}, 400), secrets.token_urlsafe(32)
        if f.get("client_id") != CLIENT:
            return JSONResponse({"error": "invalid_client"}, 400)
        if f.get("grant_type") == "authorization_code":
            challenge = base64.urlsafe_b64encode(hashlib.sha256(f.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
            rows = await db("SELECT * FROM hr.auth_exchange(%s,%s,%s,%s,%s)", digest(f.get("code", "")), challenge, f.get("redirect_uri", ""), digest(fresh), cfg.auth_session_hours)
            return grant(rows[0]["subject"], fresh) if rows else bad
        if f.get("grant_type") == "refresh_token":
            rows = await db("SELECT * FROM hr.auth_rotate(%s,%s)", digest(f.get("refresh_token", "")), digest(fresh))
            if not rows:
                return bad
            r = rows[0]
            # Tài khoản AD bị khoá thì phiên đang mở cũng dừng; tài khoản HRM bị khoá thì máy chủ MCP tự từ chối
            if r["method"] not in methods or (r["method"] == "ad" and not await anyio.to_thread.run_sync(directory.active, r["subject"])):
                await db("SELECT hr.auth_end(%s)", digest(fresh))
                return bad
            return grant(r["subject"], fresh)
        return JSONResponse({"error": "unsupported_grant_type"}, 400)

    async def logout(request: Request) -> Response:
        await db("SELECT hr.auth_end(%s)", digest((await form(request)).get("refresh_token", "")))
        return Response(status_code=204)

    async def down(request: Request, exc: Exception) -> Response:
        log.error("%s: %s", request.url.path, f"{type(exc).__name__} {exc}" if isinstance(exc, DirectoryDown) else type(exc).__name__)
        if request.url.path in ("/token", "/logout"):
            return JSONResponse({"error": "temporarily_unavailable"}, 503)
        return page("Chưa đăng nhập được", "<p>Hệ thống chưa kiểm được tài khoản. Hãy thử lại sau ít phút, hoặc báo IT nếu vẫn vậy.</p>", 503)

    async def jwks(_request: Request) -> Response:
        return JSONResponse({"keys": [jwk]})

    async def css(_request: Request) -> Response:
        return FileResponse(CSS)

    @asynccontextmanager
    async def lifespan(_app):
        async with pool:
            yield

    return Starlette(
        routes=[Route("/login", login, methods=["GET", "POST"]), Route("/password", password, methods=["GET", "POST"]), Route("/login.css", css),
                Route("/token", token, methods=["POST"]), Route("/logout", logout, methods=["POST"]), Route("/jwks", jwks)],
        exception_handlers={DirectoryDown: down, psycopg.OperationalError: down, PoolTimeout: down},
        middleware=[Middleware(ExtraHeaders, headers=HEADERS + hsts(u.scheme)),
                    Middleware(IpLimit, rule=lambda path: None if path in ("/jwks", "/login.css") else ("login", cfg.login_per_minute), hops=cfg.proxy_hops)],
        lifespan=lifespan)
