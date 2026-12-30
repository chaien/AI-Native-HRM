"""`hrm check`: soát cấu hình trước khi mở cho người dùng thật. Chỉ đọc, không in bí mật."""

import json
import re
import urllib.request
from collections.abc import Iterator
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import anyio
import jwt
import psycopg

from hrm.config import Settings
from hrm.integrations.attendance_source import SourceError, make_source
from hrm.mcp_layer.auth import OIDC_SCOPES, JwtVerifier, not_for_api
from hrm.storage.db import MIGRATIONS

LOCAL = {"localhost", "127.0.0.1", "::1"}


def run(cfg: Settings) -> Iterator[tuple[str, str]]:
    """Trả về (mức, nội dung); mức là OK, CẢNH BÁO hoặc LỖI."""
    def https(name: str, url: str | None) -> tuple[str, str]:
        u = urlsplit(url or "")
        ok = u.scheme == "https" and u.hostname not in LOCAL
        return ("OK" if ok else "LỖI", f"{name}: {url or 'chưa đặt'}" + ("" if ok else " (cần https và tên miền thật)"))

    yield https("HR_PUBLIC_URL", cfg.public_url)
    yield https("HR_ISSUER", cfg.issuer)
    if cfg.jwks_file:
        yield "LỖI", "HR_JWKS_FILE là khoá phát triển: ai giữ khoá này đều đăng nhập được thành bất kỳ ai. Bỏ đi và dùng HR_JWKS_URL."
    else:
        r = https("HR_JWKS_URL", cfg.jwks_url)
        yield r
        if r[0] == "OK":
            try:
                with urllib.request.urlopen(cfg.jwks_url, timeout=10) as f:
                    yield "OK", f"Đọc được {len(json.load(f)['keys'])} khoá ký của nhà cung cấp đăng nhập"
            except Exception as e:  # mọi lỗi mạng hay định dạng đều là không dùng được
                yield "LỖI", f"Không đọc được HR_JWKS_URL: {type(e).__name__}"
    if not set(cfg.scopes) - OIDC_SCOPES:
        yield "CẢNH BÁO", "HR_SCOPES chưa có scope riêng của API này, nên máy chủ không phân biệt chắc chắn được token cấp cho việc khác."
    if "login.microsoftonline.com" in cfg.issuer or "sts.windows.net" in cfg.issuer:
        yield from _entra(cfg)
    if cfg.ops_client_id or cfg.ops_db_url:
        yield https("HR_OPS_URL", cfg.ops_url)
        ok = cfg.ops_client_id and cfg.ops_client_id != cfg.token_audience
        yield ("OK" if ok else "LỖI"), "HR_OPS_CLIENT_ID là ứng dụng đăng nhập riêng, khác HR_AUDIENCE"
    if cfg.db_admin_url:
        yield "CẢNH BÁO", "HR_DB_ADMIN_URL đang có ở đây; máy chủ MCP không được giữ tài khoản quản trị database."
    if cfg.retention_days is None:
        yield "CẢNH BÁO", "HR_RETENTION_DAYS chưa đặt: CCCD, tài khoản ngân hàng, lương trong các yêu cầu đã xử lý được giữ vô thời hạn."
    if cfg.attendance_source == "simulated":
        yield "LỖI", "HR_ATTENDANCE_SOURCE=simulated sinh dữ liệu chấm công GIẢ."
    elif not cfg.attendance_source:
        yield "CẢNH BÁO", "Chưa có nguồn chấm công: chưa trình được bảng lương."
    else:
        yield _attendance(cfg)
        if cfg.attendance_tls != "verify" and urlsplit(cfg.attendance_db_url or "").hostname not in LOCAL:
            off = cfg.attendance_tls == "off"
            yield "LỖI" if off else "CẢNH BÁO", f"HR_ATTENDANCE_TLS={cfg.attendance_tls}: " + (
                "không bắt buộc mã hoá, mật khẩu và giờ chấm công có thể bị đọc trên mạng." if off else "có mã hoá nhưng không kiểm máy chủ; nên dùng verify.")
    try:
        with psycopg.connect(cfg.db_url, connect_timeout=10) as c:
            yield from _database(c)
    except psycopg.Error as e:
        yield "LỖI", f"Database: {type(e).__name__}"


def _entra(cfg: Settings) -> Iterator[tuple[str, str]]:
    guid = r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
    ok = re.fullmatch(rf"https://login\.microsoftonline\.com/{guid}/v2\.0", cfg.issuer)
    yield ("OK" if ok else "LỖI"), "Entra: HR_ISSUER là https://login.microsoftonline.com/<tenant id>/v2.0"
    yield ("OK" if re.fullmatch(guid, cfg.token_audience) else "LỖI"), "Entra: HR_AUDIENCE là Application (client) ID"
    yield ("OK" if cfg.identity_claim == "oid" else "LỖI"), "Entra: HR_IDENTITY_CLAIM=oid"
    if cfg.entra_bridge:
        ok = any("/" in x for x in cfg.scopes)
        yield ("OK" if ok else "LỖI"), "Entra (cầu nối): HR_SCOPES có tên đầy đủ, ví dụ api://<client id>/access"
    else:
        ok = any(x.startswith(cfg.public_url + "/") for x in cfg.scopes)
        yield ("OK" if ok else "LỖI"), f"Entra: HR_SCOPES có {cfg.public_url}/access (đúng Application ID URI = HR_PUBLIC_URL)"


def _attendance(cfg: Settings) -> tuple[str, str]:
    day = datetime.now(ZoneInfo(cfg.timezone)).date() - timedelta(days=1)
    try:
        n = len(anyio.run(make_source(cfg).extract, day, []))
    except (SourceError, ValueError) as e:
        return "LỖI", str(e)
    return ("OK" if n else "CẢNH BÁO"), f"Database chấm công: {n} lần chấm trong ngày {day:%d/%m/%Y}"


def _database(c: psycopg.Connection) -> Iterator[tuple[str, str]]:
    su, bypass, owner = c.execute("SELECT rolsuper, rolbypassrls, pg_has_role(current_user, 'hr_owner', 'MEMBER') FROM pg_roles WHERE rolname=current_user").fetchone()
    yield ("LỖI", "Tài khoản trong HR_DB_URL vượt được phân quyền dữ liệu; phải dùng hr_app.") if su or bypass or owner else ("OK", "Tài khoản database chịu phân quyền dữ liệu")
    if c.info.password in ("hr_app", "doi-mat-khau", ""):
        yield "LỖI", "Mật khẩu hr_app là mặc định hoặc trống."
    if not c.info.host.startswith("/") and c.info.host not in LOCAL:
        ssl = c.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone()[0]
        yield ("OK", "Kết nối database có mã hoá") if ssl else ("CẢNH BÁO", "Kết nối database không mã hoá; thêm ?sslmode=verify-full nếu database ở máy khác.")
    done, demo, admins, approvers = c.execute("SELECT * FROM hr.deploy_status()").fetchone()
    missing = sorted({f.name for f in MIGRATIONS.glob("*.sql")} - set(done))
    yield ("LỖI", f"Chưa áp migration: {', '.join(missing)}") if missing else ("OK", f"Database đủ {len(done)} migration")
    if demo:
        yield "LỖI", f"Có {demo} tài khoản mẫu (demo-*); không dùng database mẫu cho người thật."
    ok = admins and approvers
    yield ("OK" if ok else "LỖI", f"Quản trị quyền: {admins} người đề nghị, {approvers} người duyệt" + ("" if ok else " (cần ít nhất 1 mỗi loại: đăng nhập bằng tài khoản system để tạo, hoặc dùng hrm bootstrap-user)"))


def token(cfg: Settings, raw: str) -> Iterator[tuple[str, str]]:
    """Vì sao một access token bị từ chối. Chỉ in các trường cần cho cấu hình."""
    try:
        c = jwt.decode(raw, options={"verify_signature": False})
    except jwt.PyJWTError:
        yield "LỖI", "Token không phải JWT. Nhà cung cấp này (ví dụ Google) cần một lớp trung gian như Keycloak, xem docs/DEPLOY.md."
        return
    yield ("OK" if c.get("iss") == cfg.issuer else "LỖI"), f"iss = {c.get('iss')}; HR_ISSUER = {cfg.issuer}"
    aud = c.get("aud")
    yield ("OK" if cfg.token_audience in (aud if isinstance(aud, list) else [aud]) else "LỖI"), f"aud = {aud}; HR_AUDIENCE = {cfg.token_audience}"
    yield ("OK" if c.get(cfg.identity_claim) else "LỖI"), f"{cfg.identity_claim} = {c.get(cfg.identity_claim)} (đây là --external-id)"
    try:
        why = not_for_api(cfg, JwtVerifier(cfg)._decode(raw))
        yield ("LỖI", f"Token bị từ chối: {why}") if why else ("OK", "Token hợp lệ")
    except (jwt.PyJWTError, KeyError, RuntimeError) as e:
        yield "LỖI", f"Token bị từ chối: {type(e).__name__}"
