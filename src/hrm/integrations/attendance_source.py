"""Bước EXTRACT của ETL chấm công: nơi duy nhất biết hệ thống nguồn là gì.

Nguồn khác database: viết một lớp có `name` và `extract`, rồi thêm vào `make_source`.
Các bước Transform/Load (hrm.domain.attendance.sync) và phân quyền giữ nguyên.
"""

import hashlib
import os
import random
import ssl
import tempfile
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from functools import cache
from pathlib import Path
from typing import Protocol
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

import anyio

from hrm.config import Settings


@dataclass(frozen=True)
class RosterEntry:
    badge: str
    s_start: datetime
    s_end: datetime
    working: bool


@dataclass(frozen=True)
class RawPunch:
    ref: str  # khoá duy nhất, ổn định ở hệ thống nguồn: chạy lại ETL không tạo bản ghi trùng
    badge: str  # mã nhân viên; nguồn dùng id riêng của máy thì đổi sang mã nhân viên ngay ở bước extract
    at: datetime  # có múi giờ


class AttendanceSource(Protocol):
    name: str

    async def extract(self, day: date, roster: list[RosterEntry]) -> list[RawPunch]:
        """Mọi lần chấm của `day`. Nguồn thật có thể bỏ qua `roster`."""
        ...


class SimulatedSource:
    """GIẢ LẬP. Sinh dữ liệu ổn định theo (mã, ngày): phần lớn đúng giờ, một ít đi muộn, về sớm, quên chấm, vắng."""

    name = "simulated"

    async def extract(self, day: date, roster: list[RosterEntry]) -> list[RawPunch]:
        out: list[RawPunch] = []
        for r in roster:
            if not r.working:
                continue
            rnd = random.Random(hashlib.sha256(f"{r.badge}|{day}".encode()).digest())
            kind = rnd.choices(["ok", "late", "early", "no_out", "absent", "stay"], [70, 10, 5, 4, 3, 8])[0]
            if kind == "absent":
                continue
            come = r.s_start + timedelta(minutes=rnd.randint(5, 45) if kind == "late" else -rnd.randint(1, 20))
            leave = r.s_end + timedelta(minutes={"early": -rnd.randint(10, 90), "stay": rnd.randint(60, 180)}.get(kind, rnd.randint(0, 25)))
            out.append(RawPunch(f"{r.badge}-{day}-1", r.badge, come))
            if kind != "no_out":
                out.append(RawPunch(f"{r.badge}-{day}-2", r.badge, leave))
        if out:  # thẻ khách: minh hoạ bản ghi không khớp nhân viên nào
            out.append(RawPunch(f"KHACH01-{day}", "KHACH01", out[0].at))
        now = datetime.now().astimezone()
        return [p for p in out if p.at <= now]


class SourceError(Exception):
    """Không đọc được nguồn. Nội dung an toàn để hiển thị: không chứa mật khẩu hay câu truy vấn."""


@cache
def _freetds_verify(ca_file: Path | None) -> None:
    """pymssql không có tham số kiểm chứng chỉ; FreeTDS chỉ kiểm khi freetds.conf có `ca file`."""
    f = Path(tempfile.mkdtemp(prefix="hrm-freetds-")) / "freetds.conf"
    f.write_text(f"[global]\n\tca file = {ca_file or 'system'}\n\tcheck certificate hostname = yes\n", encoding="utf-8")
    os.environ["FREETDSCONF"] = str(f)


class DatabaseSource:
    """Đọc database của phần mềm chấm công bằng câu SELECT do quản trị hệ thống cấu hình (không phải do người dùng nhập)."""

    name = "database"

    def __init__(self, url: str, query: str, tz: str, tls: str = "verify", ca_file: Path | None = None):
        self.url, self.query, self.tz, self.tls, self.ca_file = url, query, ZoneInfo(tz), tls, ca_file
        if "%(start)s" not in query or "%(end)s" not in query:
            raise ValueError("HR_ATTENDANCE_QUERY phải lọc theo %(start)s và %(end)s.")
        if urlsplit(url).scheme not in ("mssql", "mysql", "postgresql"):
            raise ValueError("HR_ATTENDANCE_DB_URL phải bắt đầu bằng mssql://, mysql:// hoặc postgresql://.")

    def _connect(self):
        if self.ca_file and not self.ca_file.is_file():
            raise SourceError("Không đọc được tệp trong HR_ATTENDANCE_CA_FILE.")
        u = urlsplit(self.url)
        user, pw, db = unquote(u.username or ""), unquote(u.password or ""), unquote(u.path.lstrip("/"))
        if u.scheme == "mssql":
            import pymssql
            if self.tls == "verify":
                _freetds_verify(self.ca_file)
            return pymssql.connect(encryption=None if self.tls == "off" else "require", server=u.hostname, port=str(u.port or 1433), user=user, password=pw, database=db, login_timeout=10, timeout=60)
        if u.scheme == "mysql":
            import pymysql
            return pymysql.connect(ssl=self._ssl_context(), host=u.hostname, port=u.port or 3306, user=user, password=pw, database=db, connect_timeout=10, read_timeout=60)
        import psycopg
        tls = {"verify": {"sslmode": "verify-full", "sslrootcert": str(self.ca_file or "system")}, "encrypt": {"sslmode": "require"}, "off": {}}[self.tls]
        return psycopg.connect(self.url, **tls, connect_timeout=10, options="-c statement_timeout=60000 -c default_transaction_read_only=on")

    def _ssl_context(self) -> ssl.SSLContext | None:
        if self.tls == "off":
            return None
        ctx = ssl.create_default_context(cafile=self.ca_file)
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT  # CA nội bộ thường thiếu vài trường mở rộng; chữ ký và tên máy vẫn được kiểm
        if self.tls == "encrypt":
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        return ctx

    def _read(self, start: datetime, end: datetime) -> list[tuple]:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(self.query, {"start": start, "end": end})
            cols = [d[0].lower() for d in cur.description or ()]
            if not {"ref", "badge", "at"} <= set(cols):
                raise SourceError("HR_ATTENDANCE_QUERY phải trả về đủ ba cột ref, badge, at.")
            i = [cols.index(c) for c in ("ref", "badge", "at")]
            return [tuple(r[k] for k in i) for r in cur.fetchall()]
        finally:
            conn.close()

    async def extract(self, day: date, roster: list[RosterEntry]) -> list[RawPunch]:
        # Giờ trong nguồn là giờ địa phương không kèm múi giờ
        start = datetime.combine(day, time())
        try:
            rows = await anyio.to_thread.run_sync(self._read, start, start + timedelta(days=1))
        except SourceError:
            raise
        except Exception as e:  # mỗi driver một họ ngoại lệ; thông điệp gốc có thể lộ máy chủ, tài khoản
            raise SourceError(f"Không đọc được database chấm công ({type(e).__name__}).") from e
        out: dict[str, RawPunch] = {}
        codes: dict[str, set[str]] = {}
        for ref, badge, at in rows:
            if ref is None or badge is None or not isinstance(at, datetime):
                raise SourceError("Database chấm công trả về dòng thiếu ref, badge, hoặc cột at không phải kiểu ngày giờ.")
            ref, badge = str(ref), str(badge).strip().upper()
            codes.setdefault(ref, set()).add(badge)
            out[ref] = RawPunch(ref, badge, at if at.tzinfo else at.replace(tzinfo=self.tz))
        # Bảng map gắn một id trên máy với nhiều mã: không đoán là của ai, để lần chấm đó vào danh sách không khớp
        return [replace(p, badge="TRÙNG MAP: " + " / ".join(sorted(codes[r]))) if len(codes[r]) > 1 else p for r, p in out.items()]


def make_source(cfg: Settings) -> AttendanceSource | None:
    kind = cfg.attendance_source
    if not kind:
        return None
    if kind == "database":
        if not cfg.attendance_db_url or not cfg.attendance_query:
            raise ValueError("Nguồn database cần HR_ATTENDANCE_DB_URL và HR_ATTENDANCE_QUERY.")
        return DatabaseSource(cfg.attendance_db_url, cfg.attendance_query, cfg.attendance_timezone or cfg.timezone, cfg.attendance_tls, cfg.attendance_ca_file)
    if kind == "simulated":
        return SimulatedSource()
    raise ValueError(f"HR_ATTENDANCE_SOURCE không hỗ trợ: {kind}")
