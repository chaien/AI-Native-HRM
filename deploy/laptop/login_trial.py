"""Chạy thử trang đăng nhập bằng tên và mật khẩu trên laptop, với DỮ LIỆU MẪU. Cần cài trial.py trước.

    uv run --no-dev python deploy/laptop/login_trial.py                  # tạo (lần đầu) và bật
    uv run --no-dev python deploy/laptop/login_trial.py password nvkd    # cấp mật khẩu tạm cho một người mẫu
    uv run --no-dev python deploy/laptop/login_trial.py pack             # đóng gói tiện ích cho Claude Desktop
    uv run --no-dev python deploy/laptop/login_trial.py stop             # tắt

Tách khỏi bản chạy thử chính: database, cổng, khoá ký riêng. Chỉ chung máy chủ PostgreSQL. Mọi thứ chỉ nghe trên 127.0.0.1.
"""

import argparse
import json
import os
import secrets
import signal
import subprocess
import sys
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path

import trial

LOGIN_PORT, MCP_PORT, DB = 18002, 18010, "hrm_dang_nhap"
# 127.0.0.1 thay cho localhost: Windows thử IPv6 trước nên localhost chậm thêm 2 giây mỗi lần gọi
LOGIN_URL, MCP_URL = f"http://127.0.0.1:{LOGIN_PORT}", f"http://127.0.0.1:{MCP_PORT}/mcp"
DIR = trial.HOME / "dang-nhap"
KEY = DIR / "keys" / "private.pem"
SERVICES = (("login", LOGIN_PORT, "/login.css"), ("serve", MCP_PORT, "/healthz"))
EXT = Path(__file__).resolve().parents[1] / "windows" / "extension"


def settings():
    st = trial.state()
    DIR.mkdir(exist_ok=True)
    own = DIR / "state.json"
    if not own.exists():
        own.write_text(json.dumps({"auth": secrets.token_hex(24)}), encoding="utf-8")
    auth = json.loads(own.read_text(encoding="utf-8"))["auth"]
    trial.settings(st)  # xoá biến HR_* có sẵn rồi đặt giá trị của bản thử chính; bên dưới thay phần riêng
    for k in [k for k in os.environ if k.startswith("HR_OPS_")]:
        del os.environ[k]
    db = f"127.0.0.1:{trial.PG_PORT}/{DB}"
    os.environ |= {
        "HR_DB_URL": f"postgresql://hr_app:{st['app']}@{db}", "HR_DB_ADMIN_URL": f"postgresql://postgres:{st['admin']}@{db}", "HR_AUTH_DB_URL": f"postgresql://hr_auth:{auth}@{db}",
        "HR_PUBLIC_URL": MCP_URL, "HR_PORT": str(MCP_PORT), "HR_ISSUER": LOGIN_URL, "HR_AUTH_PORT": str(LOGIN_PORT), "HR_AUTH_LOCAL": "true",
        "HR_AUTH_KEY_FILE": str(KEY), "HR_JWKS_FILE": str(DIR / "keys" / "jwks.json"),
    }
    os.chdir(DIR)
    from hrm.config import Settings
    return Settings(), auth


def prepare(cfg, auth: str) -> None:
    if (DIR / "seed.ok").exists():
        return
    import psycopg

    from hrm import cli
    from hrm.login.web import load_key
    from hrm.storage.db import migrate
    trial.say("Tạo database riêng và nạp dữ liệu mẫu...")
    if not KEY.exists():
        cli.dev_keygen(KEY.parent)
    (KEY.parent / "jwks.json").write_text(json.dumps({"keys": [load_key(KEY)[1]]}))
    with psycopg.connect(cfg.db_admin_url.rpartition("/")[0] + "/postgres", autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (DB,)).fetchone():
            c.execute(f"CREATE DATABASE {DB}")
    migrate(cfg.db_admin_url, auth_password=auth)  # không đổi mật khẩu hr_app, hr_ops: bản thử chính đang dùng
    with psycopg.connect(cfg.db_admin_url) as c:
        seeded = c.execute("SELECT 1 FROM hr.employees LIMIT 1").fetchone()
    if not seeded:
        cli.seed_demo(cfg.db_admin_url)
    with psycopg.connect(cfg.db_admin_url) as c:
        c.execute("UPDATE hr.users SET external_id='local:' || username WHERE external_id LIKE 'demo-%%'", ())
    today = date.today()
    for a, b in ((60, 31), (30, 0)):
        cli.run_async(cli.etl_attendance(cfg, today - timedelta(days=a), today - timedelta(days=b)))
    (DIR / "seed.ok").touch()


def spawn(cmd: str, port: int, path: str) -> None:
    if trial.up(port, path):
        return
    # Mỗi dịch vụ chỉ nhận bí mật nó cần: MCP không có khoá ký, trang đăng nhập không có tài khoản hr_app
    hide = {"HR_DB_ADMIN_URL"} | ({"HR_AUTH_DB_URL", "HR_AUTH_KEY_FILE"} if cmd == "serve" else {"HR_DB_URL"})
    flags = {"creationflags": 0x08000000 | 0x00000200} if trial.WIN else {"start_new_session": True}
    with open(DIR / f"{cmd}.log", "ab") as log:
        p = subprocess.Popen([sys.executable, "-X", "utf8", "-c", "from hrm.cli import main; main()", cmd], cwd=DIR, env={k: v for k, v in os.environ.items() if k not in hide},
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, **flags)
    for _ in range(120):
        if trial.up(port, path):
            (DIR / f"{cmd}.pid").write_text(str(p.pid))
            return
        if p.poll() is not None:
            break
        time.sleep(0.5)
    sys.exit(f"Không bật được '{cmd}'. Xem {DIR / f'{cmd}.log'}")


def start() -> None:
    cfg, auth = settings()
    with trial.lock():
        trial.start_db()
        prepare(cfg, auth)
        for s in SERVICES:
            spawn(*s)
    print(f"Đang chạy.\n  Trang đăng nhập: {LOGIN_URL}/login (mở từ Claude)\n  Máy chủ MCP:     {MCP_URL}")


def stop() -> None:
    """Không tắt PostgreSQL: bản thử chính đang dùng chung."""
    for cmd, port, path in SERVICES:
        f = DIR / f"{cmd}.pid"
        if f.exists() and trial.up(port, path):
            os.kill(int(f.read_text()), signal.SIGTERM)
        f.unlink(missing_ok=True)


def pack() -> Path:
    """Tệp .mcpb là tệp zip; chỉ thay hai địa chỉ mặc định."""
    m = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    m |= {"name": "hrm-thu-may-nay", "display_name": "Nhân sự (thử trên máy này)"}
    m["user_config"]["hrm_url"]["default"], m["user_config"]["auth_url"]["default"] = MCP_URL, LOGIN_URL
    out = Path(__file__).resolve().parents[2] / "dist" / "hrm-thu-may-nay.mcpb"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(m, ensure_ascii=False, indent=2))
        for f in sorted((EXT / "server").iterdir()):
            z.write(f, f"server/{f.name}")
    return out


def main() -> None:
    p = argparse.ArgumentParser(description="Chạy thử trang đăng nhập bằng tên và mật khẩu")
    sub = p.add_subparsers(dest="cmd")
    for name, text in (("start", "Bật (mặc định)"), ("stop", "Tắt"), ("pack", "Đóng gói tiện ích cho Claude Desktop")):
        sub.add_parser(name, help=text)
    sub.add_parser("password", help="Cấp mật khẩu tạm").add_argument("login", help="nvkd, truongkd, giamdoc, tonggd, hrkd, cnb...")
    a = p.parse_args()
    if a.cmd in (None, "start"):
        start()
    elif a.cmd == "stop":
        stop()
        print("Đã tắt trang đăng nhập và máy chủ MCP của bản thử này.")
    elif a.cmd == "pack":
        print(pack())
    else:
        cfg, _ = settings()
        from hrm.cli import set_password
        print(f"Mật khẩu tạm của {a.login}, dùng trong 72 giờ: {set_password(cfg.db_admin_url, a.login)}\nTrang đăng nhập sẽ yêu cầu đổi. Đừng dán mật khẩu vào Claude.")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    main()
