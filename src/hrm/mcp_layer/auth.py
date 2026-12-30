"""Quyền truy cập, bước 1: xác thực access token do IdP phát hành (OAuth resource server)."""

import base64
import binascii
import json
import logging
import re
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlsplit

import anyio
import httpx2
import jwt
from mcp.server.auth.provider import AccessToken
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from hrm.config import Settings

log = logging.getLogger(__name__)
ALGORITHMS = ["RS256", "PS256", "ES256"]  # không nhận HS*/none

OIDC_SCOPES = {"openid", "profile", "email", "offline_access"}  # xin khi đăng nhập, không phải quyền gọi API này


def token_scopes(c: dict) -> list[str]:
    v = c.get("scope") or c.get("scp") or []
    return v.split() if isinstance(v, str) else [str(x) for x in v]


def not_for_api(cfg: Settings, c: dict) -> str | None:
    """Vì sao token (đã đúng chữ ký, iss, aud) không phải access token dành cho API này; None nếu đúng loại.

    ID token cũng do IdP ký với cùng iss và có thể cùng aud, nhưng chỉ để báo cho ứng dụng biết ai vừa đăng nhập.
    """
    if c.get("typ") in ("ID", "Refresh", "Logout") or "at_hash" in c or "c_hash" in c:
        return "đây là ID token, không phải access token"
    have, entra = set(token_scopes(c)), cfg.issuer.startswith("https://login.microsoftonline.com/")
    # Entra ghi scope trong token ở dạng ngắn: api://<client id>/access -> access
    missing = [s for s in cfg.scopes if s not in OIDC_SCOPES and s not in have and not (entra and s.rpartition("/")[2] in have)]
    if missing:
        return f"thiếu scope {', '.join(missing)}"
    return "không có scope nào" if entra and not have else None


class JwtVerifier:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        if cfg.jwks_file:
            self.static = jwt.PyJWKSet.from_dict(json.loads(cfg.jwks_file.read_text()))
        elif cfg.jwks_url:
            self.static, self.client = None, jwt.PyJWKClient(cfg.jwks_url, cache_keys=True, timeout=5)
        else:
            raise RuntimeError("Cần HR_JWKS_URL (hoặc HR_JWKS_FILE khi phát triển).")

    def _decode(self, token: str) -> dict:
        key = self.static[jwt.get_unverified_header(token)["kid"]] if self.static else self.client.get_signing_key_from_jwt(token)
        return jwt.decode(token, key, algorithms=ALGORITHMS, issuer=self.cfg.issuer, audience=self.cfg.token_audience,
                          options={"require": ["exp", "iss", "aud", self.cfg.identity_claim]})

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            c = await anyio.to_thread.run_sync(self._decode, token)
        except (jwt.PyJWTError, KeyError) as e:
            log.info("Từ chối token: %s", type(e).__name__)
            return None
        if why := not_for_api(self.cfg, c):
            log.warning("Từ chối token: %s", why)
            return None
        return AccessToken(
            token=token, client_id=str(c.get("azp") or c.get("client_id") or "unknown"),
            scopes=token_scopes(c), expires_at=int(c["exp"]),
            subject=str(c[self.cfg.identity_claim]), claims={"iss": c["iss"]})


def bridge_client_ok(client_id: str, form: list[tuple[str, str]], authorization: str | None) -> bool:
    """Mọi client id trong yêu cầu (thân và header Basic) đều là ứng dụng của hệ thống này."""
    ids = [v for k, v in form if k == "client_id"]
    if authorization:
        scheme, _, value = authorization.partition(" ")
        try:
            raw = base64.b64decode(value.strip(), validate=True).decode()
        except (binascii.Error, UnicodeDecodeError):
            return False
        if scheme.lower() != "basic":
            return False
        ids.append(unquote_plus(raw.partition(":")[0]))
    return bool(ids) and set(ids) == {client_id}


# ----- Dự phòng cho Entra ID -----
# Claude gửi tham số `resource` (RFC 8707); Entra v2 từ chối khi nó không khớp Application ID URI (AADSTS9010010).
# Cầu nối chỉ bỏ tham số này rồi chuyển tiếp: người dùng vẫn đăng nhập ở Microsoft, token vẫn do Entra ký và
# JwtVerifier vẫn kiểm như thường. Không lưu, không ghi log mã đăng nhập, secret hay token.
def bridge_origin(cfg: Settings) -> str:
    u = urlsplit(cfg.public_url)
    return f"{u.scheme}://{u.netloc}"


def register_entra_bridge(m, cfg: Settings, transport=None) -> None:
    t = re.fullmatch(r"https://login\.microsoftonline\.com/([0-9a-fA-F-]{36})/v2\.0", cfg.issuer)
    if not t:
        raise RuntimeError("HR_ENTRA_BRIDGE cần HR_ISSUER dạng https://login.microsoftonline.com/<tenant id>/v2.0.")
    upstream, origin = f"https://login.microsoftonline.com/{t[1]}/oauth2/v2.0", bridge_origin(cfg)

    @m.custom_route("/.well-known/oauth-authorization-server", methods=["GET"])
    async def metadata(_request: Request):
        return JSONResponse({
            "issuer": origin, "authorization_endpoint": f"{origin}/oauth/authorize", "token_endpoint": f"{origin}/oauth/token",
            "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
            **({"scopes_supported": cfg.scopes} if cfg.scopes else {})})

    @m.custom_route("/oauth/authorize", methods=["GET"])
    async def authorize(request: Request):
        q = [(k, v) for k, v in request.query_params.multi_items() if k != "resource"]
        if dict(q).get("client_id") != cfg.token_audience:  # token v2 của Entra có aud = client id của chính ứng dụng này
            return JSONResponse({"error": "invalid_client"}, 400)
        return RedirectResponse(f"{upstream}/authorize?{urlencode(q)}", 302)

    @m.custom_route("/oauth/token", methods=["POST"])
    async def token(request: Request):
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > 32_768:
                return JSONResponse({"error": "invalid_request"}, 413)
        try:
            form = [(k, v) for k, v in parse_qsl(body.decode(), keep_blank_values=True) if k != "resource"]
        except UnicodeDecodeError:
            return JSONResponse({"error": "invalid_request"}, 400)
        # Chỉ chuyển tiếp đúng việc Claude cần. Nếu không, ai cũng mượn được máy chủ này để dò mật khẩu Microsoft (grant_type=password)
        if len({k for k, _ in form}) != len(form):
            return JSONResponse({"error": "invalid_request"}, 400)
        if dict(form).get("grant_type") not in ("authorization_code", "refresh_token"):
            return JSONResponse({"error": "unsupported_grant_type"}, 400)
        if not bridge_client_ok(cfg.token_audience, form, request.headers.get("authorization")):
            return JSONResponse({"error": "invalid_client"}, 401)
        headers = {"content-type": "application/x-www-form-urlencoded"}
        if a := request.headers.get("authorization"):
            headers["authorization"] = a
        try:
            async with httpx2.AsyncClient(timeout=15, transport=transport) as c:
                r = await c.post(f"{upstream}/token", content=urlencode(form), headers=headers)
        except httpx2.HTTPError:
            return JSONResponse({"error": "temporarily_unavailable"}, 503)
        return Response(r.content, r.status_code, media_type="application/json", headers={"cache-control": "no-store"})
