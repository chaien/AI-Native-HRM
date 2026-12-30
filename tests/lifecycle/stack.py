"""Dựng cả hệ thống trên một đồng hồ giả để chạy nhiều tháng nghiệp vụ trong vài phút.

PostgreSQL riêng (thư mục tạm, xoá khi xong), `hrm serve`, `hrm ops` và `hrm etl-attendance` cùng đọc giờ từ một tệp qua libfaketime.
Không đụng tới database nào có sẵn trên máy.
"""

import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx2
import psycopg
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client

from hrm import cli
from hrm.config import Settings
from hrm.storage.db import migrate

VN = ZoneInfo("Asia/Ho_Chi_Minh")
HRM = str(Path(sys.executable).with_name("hrm"))
OPS_KEY = "khoa-kich-ban-vong-doi-dai-hon-ba-muoi-hai"
# Máy chấm công có bảng map: id trên máy -> mã nhân viên
PUNCH_QUERY = """SELECT c.id AS ref, coalesce(m.ma_nv, 'ID ' || c.id_may) AS badge, c.gio AS at FROM cham_cong c LEFT JOIN map_nhan_vien m USING (id_may)
                 WHERE c.gio >= %(start)s AND c.gio < %(end)s"""


def missing() -> str | None:
    """Lý do không chạy được trên máy này, hoặc None."""
    if not _faketime():
        return "cần libfaketime (Ubuntu: apt-get install faketime)"
    if not _pg_bin():
        return "cần PostgreSQL 16 trở lên cài trên máy này (initdb, postgres)"
    if os.getuid() == 0 and not shutil.which("runuser"):
        return "chạy bằng root thì cần runuser để PostgreSQL chạy dưới tài khoản postgres"


def _faketime() -> str | None:
    return next(iter(glob.glob("/usr/lib/*/faketime/libfaketime.so.1") + glob.glob("/usr/lib/faketime/libfaketime.so.1")), None)


def _pg_bin() -> str | None:
    found = sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"), key=lambda p: int(p.split("/")[4]))
    return os.path.dirname(found[-1]) if found else None


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Stack:
    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="hrm-vong-doi-"))
        self.dir.chmod(0o755)
        self.clock = self.dir / "clock"
        self.pg_port, self.mcp_port, self.ops_port = _port(), _port(), _port()
        self.procs: list[subprocess.Popen] = []
        self.used: dict[str, set[str]] = {}  # tool -> những người đã gọi thành công
        self.offset = timedelta()

    # ----- Đồng hồ -----
    @property
    def now(self) -> datetime:
        return datetime.now(VN) + self.offset

    def set_time(self, day: date, hour: int = 8, minute: int = 30) -> None:
        target = datetime(day.year, day.month, day.day, hour, minute, tzinfo=VN)
        assert not self.offset or target >= self.now - timedelta(seconds=2), f"Đồng hồ chỉ chạy tới: {target} < {self.now}"
        self.offset = timedelta(seconds=round((target - datetime.now(VN)).total_seconds()))
        tmp = self.clock.with_suffix(".new")
        tmp.write_text(f"{self.offset.total_seconds():+.0f}")
        tmp.chmod(0o644)
        tmp.replace(self.clock)

    # ----- Khởi động, tắt -----
    def _env(self, **extra) -> dict:
        return os.environ | {"LD_PRELOAD": _faketime(), "FAKETIME_TIMESTAMP_FILE": str(self.clock), "FAKETIME_NO_CACHE": "1",
                             "FAKETIME_DONT_FAKE_MONOTONIC": "1", "DONT_FAKE_MONOTONIC": "1", "NO_FAKE_STAT": "1", "TZ": "Asia/Ho_Chi_Minh"} | extra

    def _as_pg(self, *cmd) -> list[str]:
        return (["runuser", "-u", "postgres", "--"] if os.getuid() == 0 else []) + [str(c) for c in cmd]

    def _spawn(self, name: str, cmd: list[str], env: dict) -> None:
        with open(self.dir / f"{name}.log", "wb") as log:
            self.procs.append(subprocess.Popen(cmd, env=env, stdout=log, stderr=log, cwd=self.dir))

    def _wait(self, name: str, ready) -> None:
        for _ in range(150):
            if self.procs[-1].poll() is not None:
                break
            try:
                if ready():
                    return
            except Exception:  # chưa sẵn sàng
                pass
            time.sleep(0.2)
        raise RuntimeError(f"{name} không khởi động được:\n{(self.dir / f'{name}.log').read_text()[-3000:]}")

    def url(self, user: str, db: str = "hrm") -> str:
        return f"postgresql://{user}@127.0.0.1:{self.pg_port}/{db}"

    def start(self, day: date) -> None:
        self.set_time(day)
        data = self.dir / "pg"
        data.mkdir()
        if os.getuid() == 0:
            shutil.chown(data, "postgres", "postgres")
        bin_ = _pg_bin()
        subprocess.run(self._as_pg(f"{bin_}/initdb", "-D", data, "-U", "admin", "-A", "trust", "-E", "UTF8", "--locale=C.UTF-8", "-N"),
                       check=True, capture_output=True, cwd="/")
        # Chỉ nghe trên máy này; dữ liệu mẫu, xoá khi xong
        self._spawn("pg", self._as_pg(f"{bin_}/postgres", "-D", data, "-p", self.pg_port, "-c", "listen_addresses=127.0.0.1",
                                      "-c", "unix_socket_directories=", "-c", "fsync=off", "-c", "timezone=Asia/Ho_Chi_Minh"), self._env())
        self._wait("pg", lambda: psycopg.connect(self.url("admin", "postgres"), connect_timeout=2).close() or True)
        with psycopg.connect(self.url("admin", "postgres"), autocommit=True) as c:
            c.execute("CREATE DATABASE hrm")
            c.execute("CREATE DATABASE maychamcong")
        migrate(self.url("admin"))
        cli.seed_demo(self.url("admin"))
        with psycopg.connect(self.url("admin", "maychamcong")) as c:
            c.execute("""CREATE TABLE map_nhan_vien(id_may int PRIMARY KEY, ma_nv text);
                         CREATE TABLE cham_cong(id serial PRIMARY KEY, id_may int NOT NULL, gio timestamp NOT NULL);
                         CREATE ROLE docchamcong LOGIN; GRANT SELECT ON ALL TABLES IN SCHEMA public TO docchamcong""")
        cli.dev_keygen(self.dir / "keys")
        (self.dir / "keys").chmod(0o755)
        e = {"HR_DB_URL": self.url("hr_app"), "HR_PUBLIC_URL": f"http://127.0.0.1:{self.mcp_port}/mcp", "HR_PORT": self.mcp_port,
             "HR_ISSUER": "http://localhost:8000/dev-issuer", "HR_JWKS_FILE": self.dir / "keys/jwks.json",
             "HR_ATTENDANCE_SOURCE": "database", "HR_ATTENDANCE_DB_URL": self.url("docchamcong", "maychamcong"), "HR_ATTENDANCE_QUERY": PUNCH_QUERY, "HR_ATTENDANCE_TLS": "off",
             **{f"HR_{k}": 100_000 for k in ("USER_PER_MINUTE", "USER_PER_HOUR", "IP_PER_MINUTE", "LOGIN_PER_MINUTE")},
             "HR_OPS_DB_URL": self.url("hr_ops"), "HR_OPS_PORT": self.ops_port, "HR_OPS_URL": f"http://localhost:{self.ops_port}", "HR_OPS_AGENT_KEY": OPS_KEY}
        self.env = self._env(**{k: str(v) for k, v in e.items()})
        self.cfg = Settings(_env_file=None, public_url=e["HR_PUBLIC_URL"], issuer=e["HR_ISSUER"])
        for name, port in (("serve", self.mcp_port), ("ops", self.ops_port)):
            self._spawn(name, [HRM, name], self.env)
            self._wait(name, lambda p=port: httpx2.get(f"http://localhost:{p}/health").status_code < 500)

    def stop(self) -> None:
        for p in reversed(self.procs):
            p.terminate()
        for p in reversed(self.procs):
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()
        shutil.rmtree(self.dir, ignore_errors=True)

    # ----- Người dùng gọi MCP -----
    def token(self, external_id: str) -> str:
        now = int(self.now.timestamp())
        return cli.dev_token(self.cfg, external_id, d=self.dir / "keys", iat=now - 5, exp=now + 3600)

    def _http(self, who: str):
        return httpx2.AsyncClient(headers={"Authorization": f"Bearer {self.token('local:system' if who == 'system' else f'demo-{who}')}"}, timeout=60)

    async def tools(self, who: str) -> set[str]:
        async with self._http(who) as h, Client(streamable_http_client(self.cfg.public_url, http_client=h)) as c:
            return {t.name for t in (await c.list_tools()).tools}

    async def call(self, who: str, tool: str, /, **args):
        """Kết quả của tool; bị từ chối thì trả đối tượng có thuộc tính error."""
        async with self._http(who) as h, Client(streamable_http_client(self.cfg.public_url, http_client=h)) as c:
            r = await c.call_tool(tool, args)
        text = r.content[0].text
        if r.is_error:
            return SimpleNamespace(error=text)
        self.used.setdefault(tool, set()).add(who)
        return json.loads(text)

    # ----- Các kênh ngoài MCP -----
    def etl(self, from_day: date, to_day: date) -> dict:
        """Lịch chạy tự động, dưới tài khoản máy ETL_SERVICE."""
        r = subprocess.run([HRM, "etl-attendance", "--from", str(from_day), "--to", str(to_day)],
                           env=self.env, cwd=self.dir, capture_output=True, text=True)
        if r.returncode:
            return SimpleNamespace(error=(r.stderr or r.stdout).strip().splitlines()[-1])
        return json.loads(r.stdout)

    async def dashboard(self, who: str = "vanhanh") -> dict:
        """Đăng nhập màn hình vận hành bằng trình duyệt rồi đọc số liệu."""
        async with httpx2.AsyncClient(base_url=self.cfg.ops_url.replace("8001", str(self.ops_port)), timeout=30) as h:
            r = await h.post("/login/dev", content=f"token={self.token(f'demo-{who}')}")
            if r.status_code != 303:
                return SimpleNamespace(error=f"HTTP {r.status_code}")
            return (await h.get("/api/overview")).json()

    def punch(self, rows: list[tuple[int, datetime]]) -> None:
        """Nhân viên chấm tay trên máy."""
        with psycopg.connect(self.url("admin", "maychamcong")) as c, c.cursor() as cur:
            cur.executemany("INSERT INTO cham_cong(id_may, gio) VALUES (%s,%s)", rows)

    def map_badge(self, id_may: int, code: str) -> None:
        with psycopg.connect(self.url("admin", "maychamcong")) as c:
            c.execute("INSERT INTO map_nhan_vien VALUES (%s,%s)", (id_may, code))
