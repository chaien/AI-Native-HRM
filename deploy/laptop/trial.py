"""Chạy thử cả hệ thống trên một laptop với DỮ LIỆU MẪU. Không cần quyền quản trị, không cần Docker.

    uv run --no-dev python deploy/laptop/trial.py                  # cài, bật và đóng gói tiện ích cho Claude Desktop
    uv run --no-dev python deploy/laptop/trial.py password nvkd    # cấp mật khẩu tạm cho một người mẫu
    uv run --no-dev python deploy/laptop/trial.py start            # bật lại, ví dụ sau khi khởi động máy
    uv run --no-dev python deploy/laptop/trial.py ops              # mở màn hình vận hành
    uv run --no-dev python deploy/laptop/trial.py stop             # tắt
    uv run --no-dev python deploy/laptop/trial.py remove           # gỡ hết, kể cả dữ liệu thử

Claude Desktop chỉ vào được qua tiện ích: mỗi người đăng nhập bằng tên và mật khẩu của mình.
Mọi thứ nằm trong một thư mục riêng và chỉ nghe trên 127.0.0.1. KHÔNG dùng cho dữ liệu thật.
"""

import argparse
import contextlib
import hashlib
import io
import json
import os
import platform
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from datetime import date, timedelta
from pathlib import Path

WIN, MAC = sys.platform == "win32", sys.platform == "darwin"
PG_PORT, OPS_PORT, LOGIN_PORT, MCP_PORT, DB = 54329, 18001, 18002, 18010, "hrm_dang_nhap"
# 127.0.0.1 thay cho localhost: Windows thử IPv6 trước nên localhost chậm thêm 2 giây mỗi lần gọi
LOGIN_URL, MCP_URL = f"http://127.0.0.1:{LOGIN_PORT}", f"http://127.0.0.1:{MCP_PORT}/mcp"
PG_VERSION = "16.16.0"
PG = {  # PostgreSQL đóng gói sẵn trên Maven Central; mã băm ghi cứng để tệp bị đổi là dừng
    "windows-amd64": "f9244f7a47415f8b777b6113b59209033de598965340926d992a70dcf3f557ad",
    "darwin-arm64v8": "f8c8cbd962a25a15e918fe094813a9ad48e6c99e0c9e93a1cf98b986cb840dd7",
    "darwin-amd64": "551a49cfc9997905b271bc49e06e5e55f2874e1606d8ff88993700520addab30",
    "linux-amd64": "585c1697098e5fbc8716b26901cdb3a829e6f3be5b5efa13dfe87b7e5cc55f5b",
}
# Bản cũ nối thẳng từng vai vào Claude Desktop, không qua đăng nhập. Chỉ còn dùng để gỡ
OLD_CONNECTIONS = {"hrm-nhan-vien", "hrm-truong-khoi", "hrm-gd-nhan-su", "hrm-tong-gd", "hrm-cv-nhan-su", "hrm-cv-luong", "hrm-nhan-vien-2",
                   "hrm-nhan-vien-it", "hrm-quan-tri-quyen", "hrm-duyet-quyen", "hrm-kiem-toan"}
OLD_MCP_PORT = 18000


def home() -> Path:
    if h := os.environ.get("HRM_TRIAL_HOME"):
        return Path(h).resolve()
    base = os.environ["LOCALAPPDATA"] if WIN else "~/Library/Application Support" if MAC else "~/.local/share"
    return Path(base).expanduser() / "hrm-thu-nghiem"


HOME = home()
STATE = HOME / "state.json"
DIR = HOME / "dang-nhap"
KEY = DIR / "keys" / "private.pem"
SERVICES = {"login": (LOGIN_PORT, "/login.css"), "serve": (MCP_PORT, "/healthz"), "ops": (OPS_PORT, "/health")}
# Mỗi dịch vụ chỉ nhận bí mật nó cần: MCP không có khoá ký, trang đăng nhập không có tài khoản hr_app
SECRETS = {"login": {"HR_AUTH_DB_URL", "HR_AUTH_KEY_FILE"}, "serve": {"HR_DB_URL"}, "ops": {"HR_OPS_DB_URL"}}
ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "deploy" / "windows" / "extension"
QUIET = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL} | ({"creationflags": 0x08000000} if WIN else {})


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def state() -> dict:
    if not STATE.exists():
        sys.exit("Chưa cài. Chạy: uv run --no-dev python deploy/laptop/trial.py")
    return json.loads(STATE.read_text(encoding="utf-8"))


@contextlib.contextmanager
def lock():
    """Chỉ một tiến trình được bật máy chủ tại một thời điểm."""
    with open(HOME / "lock", "a+") as f:
        if WIN:
            import msvcrt
            f.seek(0)
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    continue
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if WIN:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def up(port: int, path: str) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # localhost không đi qua proxy công ty
        return opener.open(f"http://127.0.0.1:{port}{path}", timeout=3).status == 200
    except OSError:
        return False


def pg(tool: str) -> str:
    return str(HOME / "pgsql" / "bin" / (tool + (".exe" if WIN else "")))


def settings():
    """Đặt biến môi trường cho mã của hệ thống rồi đọc cấu hình. Đứng ở thư mục riêng để không dính tệp .env của dự án."""
    st = state()
    if "auth" not in st:
        sys.exit("Bản cài này thuộc phiên bản cũ. Chạy lại: uv run --no-dev python deploy/laptop/trial.py")
    for k in [k for k in os.environ if k.startswith("HR_")]:
        del os.environ[k]
    db = f"127.0.0.1:{PG_PORT}/{DB}"
    os.environ |= {
        "HR_DB_URL": f"postgresql://hr_app:{st['app']}@{db}", "HR_DB_ADMIN_URL": f"postgresql://postgres:{st['admin']}@{db}",
        "HR_AUTH_DB_URL": f"postgresql://hr_auth:{st['auth']}@{db}", "HR_OPS_DB_URL": f"postgresql://hr_ops:{st['ops']}@{db}",
        "HR_PUBLIC_URL": MCP_URL, "HR_PORT": str(MCP_PORT), "HR_ISSUER": LOGIN_URL, "HR_AUTH_PORT": str(LOGIN_PORT), "HR_AUTH_LOCAL": "true",
        "HR_AUTH_KEY_FILE": str(KEY), "HR_JWKS_FILE": str(DIR / "keys" / "jwks.json"), "HR_ATTENDANCE_SOURCE": "simulated",
        "HR_OPS_URL": f"http://localhost:{OPS_PORT}", "HR_OPS_PORT": str(OPS_PORT),
    }
    os.chdir(DIR)
    from hrm.config import Settings
    return Settings()


def install_pg() -> None:
    if (HOME / "pgsql.ok").exists():
        return
    arch = "arm64v8" if platform.machine().lower() in ("arm64", "aarch64") and not WIN else "amd64"
    key = f"{'windows' if WIN else 'darwin' if MAC else 'linux'}-{arch}"
    if key not in PG:
        sys.exit(f"Chưa hỗ trợ loại máy này: {key}")
    if WIN and (miss := [d for d in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll") if not (Path(os.environ["SystemRoot"]) / "System32" / d).exists()]):
        sys.exit(f"Windows thiếu {', '.join(miss)}. Cài rồi chạy lại: winget install Microsoft.VCRedist.2015+.x64")
    say("Tải PostgreSQL (15-60 MB)...")
    name = f"embedded-postgres-binaries-{key}"
    with urllib.request.urlopen(f"https://repo1.maven.org/maven2/io/zonky/test/postgres/{name}/{PG_VERSION}/{name}-{PG_VERSION}.jar", timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != PG[key]:
        sys.exit("Tệp PostgreSQL tải về không đúng mã băm; dừng lại. Kiểm tra mạng hoặc proxy.")
    z = zipfile.ZipFile(io.BytesIO(data))
    txz = next(n for n in z.namelist() if n.endswith(".txz"))
    shutil.rmtree(HOME / "pgsql", ignore_errors=True)
    with tarfile.open(fileobj=io.BytesIO(z.read(txz))) as t:
        t.extractall(HOME / "pgsql", filter="data")
    (HOME / "pgsql.ok").touch()


def start_db() -> None:
    d = str(HOME / "data")
    if subprocess.run([pg("pg_ctl"), "status", "-D", d], **QUIET).returncode == 0:
        return
    if subprocess.run([pg("pg_ctl"), "start", "-w", "-D", d, "-l", str(HOME / "postgres.log")], **QUIET).returncode:
        sys.exit(f"Không bật được PostgreSQL. Xem {HOME / 'postgres.log'}")


def start_web(cmd: str) -> None:
    port, path = SERVICES[cmd]
    if up(port, path):
        return
    hide = {"HR_DB_ADMIN_URL"}.union(*SECRETS.values()) - SECRETS[cmd]
    flags = {"creationflags": 0x08000000 | 0x00000200} if WIN else {"start_new_session": True}  # sống tiếp khi cửa sổ này đóng
    with open(DIR / f"{cmd}.log", "ab") as log:
        p = subprocess.Popen([sys.executable, "-X", "utf8", "-c", "from hrm.cli import main; main()", cmd], cwd=DIR, env={k: v for k, v in os.environ.items() if k not in hide},
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, **flags)
    for _ in range(120):
        if up(port, path):
            (DIR / f"{cmd}.pid").write_text(str(p.pid))
            return
        if p.poll() is not None:
            break
        time.sleep(0.5)
    sys.exit(f"Không bật được '{cmd}'. Xem {DIR / f'{cmd}.log'}")


def start(*more: str):
    cfg = settings()
    with lock():
        start_db()
        for cmd in ("login", "serve", *more):
            start_web(cmd)
    return cfg


def stop_web() -> None:
    old = [(HOME / "serve.pid", OLD_MCP_PORT, "/healthz"), (HOME / "ops.pid", OPS_PORT, "/health")]
    for f, port, path in [(DIR / f"{cmd}.pid", *where) for cmd, where in SERVICES.items()] + old:
        if f.exists() and up(port, path):  # không trả lời thì số pid có thể đã thuộc chương trình khác
            os.kill(int(f.read_text()), signal.SIGTERM)
            for _ in range(40):
                if not up(port, path):
                    break
                time.sleep(0.25)
        f.unlink(missing_ok=True)


def stop() -> None:
    stop_web()
    if (HOME / "data").exists():
        subprocess.run([pg("pg_ctl"), "stop", "-D", str(HOME / "data"), "-m", "fast"], **QUIET)


def setup() -> None:
    if not str(HOME).isascii():
        sys.exit(f"Đường dẫn {HOME} có dấu, PostgreSQL không chạy được ở đó. Đặt biến HRM_TRIAL_HOME sang thư mục không dấu, ví dụ C:\\hrm-thu-nghiem.")
    HOME.mkdir(parents=True, exist_ok=True)
    if not WIN:
        HOME.chmod(0o700)
    DIR.mkdir(exist_ok=True)
    have = state() if STATE.exists() else {}
    st = {k: secrets.token_hex(24) for k in ("admin", "app", "ops", "auth")} | have
    if st != have:
        STATE.write_text(json.dumps(st), encoding="utf-8")
    stop_web()  # chạy lại sau khi cập nhật mã nguồn thì phải dùng mã mới
    drop_old_connections()
    install_pg()
    if not (HOME / "data" / "PG_VERSION").exists():
        say("Tạo database...")
        pw = HOME / "pw"
        pw.write_text(st["admin"])
        r = subprocess.run([pg("initdb"), "-D", str(HOME / "data"), "-U", "postgres", "-E", "UTF8", "--locale=C", "--locale-provider=icu", "--icu-locale=vi", "-A", "scram-sha-256", f"--pwfile={pw}"],
                           stdin=subprocess.DEVNULL, capture_output=True)
        pw.unlink()
        if r.returncode:
            sys.exit("Không tạo được database:\n" + r.stderr.decode(errors="replace"))
        with open(HOME / "data" / "postgresql.conf", "a", encoding="utf-8") as f:
            f.write(f"\nlisten_addresses = '127.0.0.1'\nport = {PG_PORT}\nunix_socket_directories = ''\n")
    cfg = settings()
    with lock():
        start_db()
        import psycopg

        from hrm import cli
        from hrm.login.web import load_key
        from hrm.storage.db import migrate
        with psycopg.connect(cfg.db_admin_url.rpartition("/")[0] + "/postgres", autocommit=True) as c:
            if not c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (DB,)).fetchone():
                c.execute(f"CREATE DATABASE {DB}")
        migrate(cfg.db_admin_url, st["app"], st["ops"], st["auth"])
        if not KEY.exists():
            cli.dev_keygen(KEY.parent)
        (KEY.parent / "jwks.json").write_text(json.dumps({"keys": [load_key(KEY)[1]]}))
        if not (DIR / "seed.ok").exists():
            say("Nạp dữ liệu mẫu và chấm công giả lập...")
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
    start()
    print(f"""
Hệ thống đang chạy với dữ liệu mẫu. Còn ba bước:

1. Cài tiện ích: Claude Desktop > Settings > Extensions > Advanced settings > Install Extension, chọn tệp
     {pack()}
2. Lấy mật khẩu tạm, ví dụ cho nhân viên Phạm Văn Bán (nvkd):
     uv run --no-dev python deploy/laptop/trial.py password nvkd
3. Nói với Claude: "Đăng nhập hệ thống nhân sự", rồi nhập tên và mật khẩu trên trang web vừa mở.""")
    if not WIN:
        print("\nLưu ý: tiện ích hiện chỉ cài được trên Windows.")


def pack() -> Path:
    """Tệp .mcpb là tệp zip; chỉ thay tên và hai địa chỉ mặc định."""
    m = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    m |= {"name": "hrm-thu-may-nay", "display_name": "Nhân sự (thử trên máy này)"}
    m["user_config"]["hrm_url"]["default"], m["user_config"]["auth_url"]["default"] = MCP_URL, LOGIN_URL
    out = ROOT / "dist" / "hrm-thu-may-nay.mcpb"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(m, ensure_ascii=False, indent=2))
        for f in sorted((EXT / "server").iterdir()):
            z.write(f, f"server/{f.name}")
    return out


def ops_token(cfg) -> str:
    import jwt

    from hrm.login.web import load_key
    key, jwk = load_key(KEY)
    now = int(time.time())
    return jwt.encode({"iss": cfg.issuer, "aud": cfg.token_audience, "sub": "local:vanhanh", "iat": now, "exp": now + 8 * 3600, "client_id": "trial-ops"},
                      key, algorithm="RS256", headers={"kid": jwk["kid"]})


def desktop_configs() -> list[Path]:
    if WIN:
        # Bản cài kiểu MSIX đọc cấu hình trong thư mục riêng của gói
        dirs = [Path(os.environ["APPDATA"]) / "Claude", *Path(os.environ["LOCALAPPDATA"]).glob("Packages/Claude_*/LocalCache/Roaming/Claude")]
    else:
        dirs = [Path("~/Library/Application Support/Claude" if MAC else "~/.config/Claude").expanduser()]
    return [d / "claude_desktop_config.json" for d in dirs if d.is_dir()]


def drop_old_connections() -> None:
    """Gỡ các kết nối theo vai do bản cũ thêm vào Claude Desktop; giữ nguyên mọi thứ khác và để lại bản sao lưu."""
    for f in desktop_configs():
        if not f.exists():
            continue
        text = f.read_text(encoding="utf-8-sig")
        try:
            cfg = json.loads(text or "{}")
        except ValueError:
            say(f"Bỏ qua {f}: không phải JSON hợp lệ.")
            continue
        servers = cfg.get("mcpServers", {})
        if not OLD_CONNECTIONS & servers.keys():
            continue
        backup = f.with_suffix(".truoc-hrm.json")
        if not backup.exists():
            backup.write_text(text, encoding="utf-8")
        cfg["mcpServers"] = {k: v for k, v in servers.items() if k not in OLD_CONNECTIONS}
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(f)
        say("Đã gỡ các kết nối theo vai của bản cũ. Thoát hẳn Claude Desktop rồi mở lại.")


def main() -> None:
    p = argparse.ArgumentParser(description="Chạy thử hệ thống nhân sự trên laptop")
    sub = p.add_subparsers(dest="cmd")
    for name, text in (("setup", "Cài, bật và đóng gói tiện ích (mặc định)"), ("start", "Bật lại"), ("stop", "Tắt"), ("pack", "Chỉ đóng gói lại tiện ích"),
                       ("ops", "Mở màn hình vận hành"), ("remove", "Gỡ hết, kể cả dữ liệu thử")):
        sub.add_parser(name, help=text)
    sub.add_parser("password", help="Cấp mật khẩu tạm").add_argument("login", help="nvkd, truongkd, giamdoc, tonggd, hrkd, cnb...")
    a = p.parse_args()
    if a.cmd in (None, "setup"):
        setup()
    elif a.cmd == "start":
        start()
        print("Đang chạy.")
    elif a.cmd == "stop":
        state()
        stop()
        print("Đã tắt. Bật lại bằng lệnh start.")
    elif a.cmd == "pack":
        print(pack())
    elif a.cmd == "password":
        cfg = start()
        from hrm.cli import set_password
        print(f"Mật khẩu tạm của {a.login}, dùng trong 72 giờ: {set_password(cfg.db_admin_url, a.login)}\nTrang đăng nhập sẽ yêu cầu đổi. Đừng dán mật khẩu vào Claude.")
    elif a.cmd == "ops":
        cfg = start("ops")
        print(f"Mở {cfg.ops_url} rồi dán mã đăng nhập:\n\n{ops_token(cfg)}\n")
    elif a.cmd == "remove":
        state()  # chỉ xoá thư mục do chính bộ cài này tạo
        drop_old_connections()
        stop()
        time.sleep(1)
        shutil.rmtree(HOME)
        print(f"Đã xoá {HOME}. Gỡ tiện ích trong Claude Desktop: Settings > Extensions.")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    main()
