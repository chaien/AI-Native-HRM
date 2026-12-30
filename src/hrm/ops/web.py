"""HTTP của màn hình vận hành: đăng nhập OIDC, phiên bằng cookie đã ký, một API chỉ đọc và các tệp tĩnh."""

import base64
import hashlib
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import anyio
import httpx2
import jwt
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from hrm.config import Settings
from hrm.headers import ExtraHeaders, hsts
from hrm.mcp_layer.auth import JwtVerifier
from hrm.ratelimit import IpLimit
from hrm.storage.db import make_pool

from .service import DatabaseDown, NotAllowed, OpsService, SessionEnded

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
SESSION_HOURS = 8
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"


HEADERS = [(b"content-security-policy", CSP.encode()), (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
           (b"x-frame-options", b"DENY"), (b"cache-control", b"no-store")]


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    """`title` và `body` luôn là hằng trong mã, không chứa dữ liệu từ ngoài."""
    return HTMLResponse(f'<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{title}</title>'
                        f'<link rel="stylesheet" href="/static/app.css"><main class="gate"><h1>{title}</h1>{body}</main></html>', status)


def build_ops_app(cfg: Settings, transport=None) -> Starlette:
    u = urlsplit(cfg.ops_url)
    dev = cfg.jwks_file is not None  # khoá phát triển: đăng nhập bằng `hrm dev-token`, chỉ cho máy cá nhân
    cfg.refuse_public_dev_key("HR_OPS_URL", cfg.ops_url)
    if not dev:
        if u.scheme != "https":
            raise RuntimeError("HR_OPS_URL phải là https.")
        if not cfg.ops_client_id or not cfg.ops_client_secret:
            raise RuntimeError("Cần HR_OPS_CLIENT_ID và HR_OPS_CLIENT_SECRET.")
        if len(cfg.ops_session_key or "") < 32:
            raise RuntimeError("HR_OPS_SESSION_KEY phải dài ít nhất 32 ký tự ngẫu nhiên.")
    if cfg.ops_agent_key and len(cfg.ops_agent_key) < 32:
        raise RuntimeError("HR_OPS_AGENT_KEY phải dài ít nhất 32 ký tự ngẫu nhiên.")
    if not cfg.ops_db_url:
        raise RuntimeError("Cần HR_OPS_DB_URL (tài khoản hr_ops).")
    key = cfg.ops_session_key or secrets.token_hex(32)
    prefix = "__Host-" if u.scheme == "https" else ""
    C_SESSION, C_STATE = prefix + "hrm_ops", prefix + "hrm_ops_login"
    origin = f"{u.scheme}://{u.netloc}"
    verifier = JwtVerifier(cfg if dev else cfg.model_copy(update={"audience": cfg.ops_client_id}))
    pool = make_pool(cfg.ops_db_url, cfg.timezone)
    svc = OpsService(cfg, pool, transport)

    def seal(kind: str, minutes: int, **claims) -> str:
        return jwt.encode({**claims, "kind": kind, "exp": int(time.time()) + minutes * 60}, key, algorithm="HS256")

    def unseal(request: Request, name: str, kind: str) -> dict | None:
        try:
            c = jwt.decode(request.cookies.get(name, ""), key, algorithms=["HS256"], options={"require": ["exp"]})
        except jwt.PyJWTError:
            return None
        if kind == "session" and not c.get("jti"):
            return None
        return c if c.get("kind") == kind else None  # cookie đăng nhập dở không dùng làm phiên được

    def set_cookie(r: Response, name: str, value: str, minutes: int) -> None:
        r.set_cookie(name, value, max_age=minutes * 60, path="/", secure=u.scheme == "https", httponly=True, samesite="lax")

    async def enter(external_id: str) -> Response:
        try:
            ok = await svc.login(external_id)
        except DatabaseDown:
            return _page("Chưa đăng nhập được", "<p>Không kết nối được database. Thử lại sau ít phút.</p>", 503)
        if not ok:
            return _page("Chưa có quyền", "<p>Tài khoản của bạn chưa có vai trò OPERATOR, hoặc đang bị khoá. Nhờ quản trị quyền gán vai trò này trong Claude.</p>", 403)
        r = RedirectResponse("/", 303)
        set_cookie(r, C_SESSION, seal("session", SESSION_HOURS * 60, sub=external_id, jti=secrets.token_urlsafe(24)), SESSION_HOURS * 60)
        r.delete_cookie(C_STATE, path="/", secure=u.scheme == "https", httponly=True, samesite="lax")
        return r

    # ----- Đăng nhập -----
    async def discover() -> dict:
        async with httpx2.AsyncClient(timeout=10, transport=transport) as h:
            r = await h.get(cfg.issuer.rstrip("/") + "/.well-known/openid-configuration")
            r.raise_for_status()
            return r.json()

    async def login(_request: Request) -> Response:
        if dev:
            return _page("Đăng nhập phát triển", '<p>Dán kết quả của <code>hrm dev-token &lt;external_id&gt;</code>.</p>'
                         '<form method="post" action="/login/dev"><input name="token" aria-label="Token" autocomplete="off" required><button>Vào</button></form>')
        try:
            meta = await discover()
        except httpx2.HTTPError:
            return _page("Chưa đăng nhập được", "<p>Không kết nối được nhà cung cấp đăng nhập. Thử lại sau ít phút.</p>", 503)
        state, nonce, ver = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).rstrip(b"=").decode()
        r = RedirectResponse(meta["authorization_endpoint"] + "?" + urlencode({
            "client_id": cfg.ops_client_id, "response_type": "code", "redirect_uri": f"{origin}/auth/callback", "scope": "openid profile",
            "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}), 302)
        set_cookie(r, C_STATE, seal("login", 10, state=state, nonce=nonce, ver=ver), 10)
        return r

    async def callback(request: Request) -> Response:
        failed = _page("Đăng nhập không thành công", '<p>Phiên đăng nhập hết hạn hoặc không hợp lệ.</p><p><a href="/login">Đăng nhập lại</a></p>', 400)
        saved, q = unseal(request, C_STATE, "login"), request.query_params
        if not saved or not q.get("code") or not secrets.compare_digest(saved["state"].encode(), q.get("state", "").encode()):
            return failed
        try:
            meta = await discover()
            async with httpx2.AsyncClient(timeout=15, transport=transport) as h:
                r = await h.post(meta["token_endpoint"], data={
                    "grant_type": "authorization_code", "code": q["code"], "redirect_uri": f"{origin}/auth/callback", "code_verifier": saved["ver"],
                    "client_id": cfg.ops_client_id, "client_secret": cfg.ops_client_secret})
            if r.status_code != 200:
                log.warning("Đổi mã đăng nhập thất bại: HTTP %s", r.status_code)
                return failed
            claims = await anyio.to_thread.run_sync(verifier._decode, r.json()["id_token"])
        except (httpx2.HTTPError, jwt.PyJWTError, KeyError, ValueError) as e:
            log.warning("Đăng nhập thất bại: %s", type(e).__name__)
            return failed
        if not secrets.compare_digest(str(claims.get("nonce", "")).encode(), saved["nonce"].encode()):
            return failed
        return await enter(str(claims[cfg.identity_claim]))

    async def dev_login(request: Request) -> Response:
        body = await request.body()
        t = await verifier.verify_token(parse_qs(body[:10_000].decode(errors="replace")).get("token", [""])[0].strip())
        return await enter(t.subject) if t else _page("Token không hợp lệ", '<p><a href="/login">Thử lại</a></p>', 400)

    async def logout(request: Request) -> Response:
        if s := unseal(request, C_SESSION, "session"):
            try:
                await svc.logout(s["jti"], s["exp"])
            except DatabaseDown:  # giữ cookie để bấm lại được; không báo đã đăng xuất khi phiên còn sống
                return _page("Chưa đăng xuất được", "<p>Không kết nối được database nên phiên vẫn còn hiệu lực. Thử lại sau ít phút.</p>", 503)
        r = _page("Đã đăng xuất", '<p><a href="/login">Đăng nhập lại</a></p>')
        r.delete_cookie(C_SESSION, path="/", secure=u.scheme == "https", httponly=True, samesite="lax")
        return r

    # ----- Màn hình -----
    async def index(request: Request) -> Response:
        return FileResponse(STATIC / "index.html") if unseal(request, C_SESSION, "session") else RedirectResponse("/login", 302)

    async def overview(request: Request) -> Response:
        s = unseal(request, C_SESSION, "session")
        if not s:
            return JSONResponse({"error": "Phiên đã hết hạn."}, 401)
        try:
            return Response(json.dumps(await svc.overview(s["sub"], s["jti"]), ensure_ascii=False, default=str), media_type="application/json")
        except SessionEnded:
            return JSONResponse({"error": "Phiên đã đăng xuất."}, 401)
        except NotAllowed:
            return JSONResponse({"error": "Bạn không còn quyền xem màn hình này."}, 403)
        except DatabaseDown:
            return JSONResponse({"error": "Không kết nối được database."}, 503)

    async def metrics(request: Request) -> Response:
        """Agent trên máy chủ gửi số đo về. Đây là đường ghi duy nhất, và chỉ ghi được vào bảng số đo."""
        try:
            body = b""
            async for chunk in request.stream():
                body += chunk
                if len(body) > 2_000:
                    return JSONResponse({"error": "Quá dài."}, 413)
            d = json.loads(body)
            values = [float(d[k]) for k in ("cpu", "mem", "disk")]
            if not all(0 <= v <= 100 for v in values):
                raise ValueError
            await svc.record(str(d["server"]), request.headers.get("authorization", "").removeprefix("Bearer "), *values)
        except (ValueError, KeyError, TypeError):
            return JSONResponse({"error": "Số đo không hợp lệ."}, 400)
        except NotAllowed:
            return JSONResponse({"error": "Mã của agent không đúng."}, 401)
        except DatabaseDown:
            return JSONResponse({"error": "Không kết nối được database."}, 503)
        return Response(status_code=204)

    async def health(_request: Request) -> Response:
        return JSONResponse({"ok": True})

    def limit(path: str) -> tuple[str, int] | None:
        if path.startswith("/static/") or path == "/health":
            return None
        return "metrics" if path == "/api/metrics" else "web", cfg.login_per_minute

    @asynccontextmanager
    async def lifespan(_app):
        await pool.open(wait=False)  # database hỏng thì trang vẫn phải lên để báo điều đó
        try:
            yield
        finally:
            await pool.close()

    return Starlette(
        routes=[Route("/", index), Route("/login", login), Route("/auth/callback", callback), Route("/logout", logout, methods=["POST"]),
                Route("/api/overview", overview), Route("/api/metrics", metrics, methods=["POST"]), Route("/health", health), *([Route("/login/dev", dev_login, methods=["POST"])] if dev else []),
                Mount("/static", StaticFiles(directory=STATIC))],
        middleware=[Middleware(ExtraHeaders, headers=HEADERS + hsts(u.scheme)), Middleware(IpLimit, rule=limit, hops=cfg.proxy_hops),
                    Middleware(TrustedHostMiddleware, allowed_hosts=[u.hostname, "127.0.0.1"])], lifespan=lifespan)
