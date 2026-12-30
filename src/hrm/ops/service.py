"""Lớp logic của màn hình vận hành: lấy số liệu từ database và rút ra việc cần chú ý. Không biết gì về HTTP."""

import hashlib
import hmac
import logging
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx2
import psycopg
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from hrm.config import Settings
from hrm.storage.db import MIGRATIONS

from .cloud import CloudMetrics

log = logging.getLogger(__name__)
DENIED_ALERT = 20  # số lần bị từ chối trong ngày của một người thì báo
SERVER_NAME = re.compile(r"[a-z0-9][a-z0-9.-]{0,62}")


def agent_token(key: str, server: str) -> str:
    """Mỗi máy chủ một mã riêng, suy ra từ khoá chung: lộ mã của một máy thì không giả được máy khác."""
    return hmac.new(key.encode(), f"agent:{server}".encode(), hashlib.sha256).hexdigest()


class NotAllowed(Exception):
    """Tài khoản không có, bị khoá, hoặc không có quyền ops.view."""


class SessionEnded(Exception):
    """Phiên đã đăng xuất."""


class DatabaseDown(Exception):
    pass


class OpsService:
    def __init__(self, cfg: Settings, pool: AsyncConnectionPool, transport=None):
        self.cfg, self.pool, self.transport = cfg, pool, transport
        self.cloud = CloudMetrics(cfg.ops_gcp_project, transport) if cfg.ops_gcp_project else None

    async def login(self, external_id: str) -> bool:
        """Có được vào không; ghi nhật ký cả hai trường hợp."""
        try:
            async with self.pool.connection(timeout=5) as c:
                return (await (await c.execute("SELECT hr.ops_log_login(%s) AS ok", (external_id,))).fetchone())["ok"]
        except (psycopg.OperationalError, PoolTimeout) as e:
            raise DatabaseDown from e

    async def logout(self, session_id: str, expires: int) -> None:
        try:
            async with self.pool.connection(timeout=5) as c:
                await c.execute("SELECT hr.ops_end_session(%s,%s)", (session_id, datetime.fromtimestamp(expires, UTC)))
        except (psycopg.OperationalError, PoolTimeout) as e:
            raise DatabaseDown from e

    async def record(self, server: str, token: str, cpu: float, mem: float, disk: float) -> None:
        key = self.cfg.ops_agent_key
        if not key or not SERVER_NAME.fullmatch(server) or not hmac.compare_digest(agent_token(key, server).encode(), token.encode()):
            raise NotAllowed
        try:
            async with self.pool.connection(timeout=5) as c:
                await c.execute("SELECT hr.ops_record_metrics(%s,%s::real,%s::real,%s::real)", (server, cpu, mem, disk))
        except (psycopg.OperationalError, PoolTimeout) as e:
            raise DatabaseDown from e

    async def overview(self, external_id: str, session_id: str) -> dict:
        """Quyền được kiểm lại ở mỗi lần gọi: khoá tài khoản hoặc thu vai trò có hiệu lực ngay."""
        try:
            async with self.pool.connection(timeout=5) as c:
                await c.execute("SET TRANSACTION READ ONLY")
                if (await (await c.execute("SELECT hr.ops_session_ended(%s) AS x", (session_id,))).fetchone())["x"]:
                    raise SessionEnded
                user = await (await c.execute("SELECT * FROM hr.ops_session(%s)", (external_id,))).fetchone()
                if not user:
                    raise NotAllowed
                f = (await (await c.execute("SELECT hr.ops_facts() AS f")).fetchone())["f"]
        except (psycopg.OperationalError, PoolTimeout) as e:
            log.warning("Không đọc được database: %s", type(e).__name__)
            raise DatabaseDown from e
        f["user"] = user["display_name"]
        f["mcp_ok"] = await self.mcp_ok()
        f["cloud_error"] = False
        if self.cloud:
            try:
                f["servers"] += await self.cloud.servers()
            except (httpx2.HTTPError, KeyError, ValueError) as e:
                log.warning("Không đọc được Cloud Monitoring: %s", type(e).__name__)
                f["cloud_error"] = True
        sys = f.pop("system")
        sys["migrations_missing"] = sorted({m.name for m in MIGRATIONS.glob("*.sql")} - set(sys["migrations"]))
        f["issues"] = issues(f, sys, attendance=bool(self.cfg.attendance_source))
        return f

    async def mcp_ok(self) -> bool:
        """Gọi đúng địa chỉ công khai mà Claude dùng; trang siêu dữ liệu này không cần đăng nhập."""
        scheme, _, rest = self.cfg.public_url.partition("://")
        host, _, path = rest.partition("/")
        local = urlsplit(self.cfg.public_url).hostname in ("localhost", "127.0.0.1", "::1")
        try:
            # Địa chỉ trên chính máy này không đi qua proxy: proxy công ty trả 403 và gây báo động giả
            async with httpx2.AsyncClient(timeout=4, transport=self.transport, trust_env=not local) as h:
                return (await h.get(f"{scheme}://{host}/.well-known/oauth-protected-resource/{path}")).status_code == 200
        except httpx2.HTTPError:
            return False


def server_state(s: dict, now: datetime) -> list[tuple[str, str]]:
    """Mức và mô tả của từng vấn đề trên một máy chủ."""
    if now - datetime.fromisoformat(s["last"]) > (timedelta(minutes=45) if s.get("cloud") else timedelta(minutes=5)):
        # Cloud Run không có người dùng thì không có số đo; máy có agent mà im lặng mới là sự cố
        return [] if s.get("cloud") else [("critical", "không gửi số liệu")]
    c, out = s["current"], []
    if (s["cpu_15m"] or 0) >= 90:
        out.append(("serious", f"CPU trung bình 15 phút {s['cpu_15m']:.0f}%"))
    if (c["mem"] or 0) >= 90:
        out.append(("serious", f"RAM {c['mem']:.0f}%"))
    if (c["disk"] or 0) >= 80:
        out.append(("critical" if c["disk"] >= 95 else "serious" if c["disk"] >= 90 else "warning", f"ổ đĩa đã dùng {c['disk']:.0f}%"))
    return out


def issues(f: dict, sys: dict, attendance: bool) -> list[dict]:
    """Việc cần chú ý, nặng trước."""
    now = datetime.fromisoformat(f["now"])
    out: list[dict] = []

    def add(level: str, title: str, action: str) -> None:
        out.append({"level": level, "title": title, "action": action})

    if not f["mcp_ok"]:
        add("critical", "Không gọi được máy chủ MCP: người dùng không làm việc được qua Claude", "Kiểm tra dịch vụ máy chủ MCP và tên miền.")
    if sys["migrations_missing"]:
        add("critical", f"Database thiếu bản nâng cấp: {', '.join(sys['migrations_missing'])}", "Chạy hrm migrate.")
    for s in f["servers"]:
        for level, text in server_state(s, now):
            add(level, f"{s['name']}: {text}", "Kiểm tra máy và agent." if text == "không gửi số liệu" else "Xem biểu đồ 24 giờ của máy này bên dưới.")
    if f["cloud_error"]:
        add("serious", "Không đọc được số liệu máy chủ từ Google Cloud", "Kiểm tra tài khoản dịch vụ có quyền roles/monitoring.viewer.")
    for a in f["access"]:
        if a["denied"] >= DENIED_ALERT:
            add("serious", f"{a['name'] or 'Người chưa có tài khoản'}: bị từ chối {a['denied']} lần hôm nay", "Có thể đang dò quyền hoặc lấy dữ liệu hàng loạt. Xem audit_search với outcome=denied; cần chặn ngay thì khoá tài khoản.")
    if sys["errors_24h"]:
        add("serious", f"{sys['errors_24h']} lỗi hệ thống trong 24 giờ qua", "Xem nhật ký máy chủ, hoặc audit_search với outcome=error trong Claude.")
    if attendance:  # theo lịch: mỗi giờ từ 8:10 đến 22:10
        ok, err = (datetime.fromisoformat(x) if x else None for x in (sys["etl_ok"], sys["etl_error"]))
        if err and (not ok or err > ok):
            add("serious", "Lần đồng bộ chấm công gần nhất bị lỗi", "Xem lý do bằng audit_search với tool=cli:etl-attendance trong Claude.")
        elif not ok or now - ok > timedelta(hours=3 if now.hour >= 11 else 13):
            add("serious", f"Chấm công chưa đồng bộ từ {ok:%H:%M %d/%m}" if ok else "Chưa từng đồng bộ chấm công", "Kiểm tra bộ lập lịch của hrm etl-attendance.")
    return sorted(out, key=lambda x: ("critical", "serious", "warning").index(x["level"]))
