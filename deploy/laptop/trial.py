"""Chạy thử cả hệ thống trên một laptop (Windows, macOS, Linux) với DỮ LIỆU MẪU. Không cần quyền quản trị, không cần Docker.

    uv run --no-dev python deploy/laptop/trial.py            # cài, chạy, nối vào Claude Desktop
    uv run --no-dev python deploy/laptop/trial.py ops        # mở màn hình vận hành
    uv run --no-dev python deploy/laptop/trial.py stop       # tắt
    uv run --no-dev python deploy/laptop/trial.py remove     # gỡ hết, kể cả dữ liệu thử

Mọi thứ nằm trong một thư mục riêng và chỉ nghe trên 127.0.0.1. KHÔNG dùng cho dữ liệu thật: ai ngồi trước máy cũng vào được mọi vai.
"""

import argparse
import asyncio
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
PG_PORT, MCP_PORT, OPS_PORT = 54329, 18000, 18001
PG_VERSION = "16.16.0"
PG = {  # PostgreSQL đóng gói sẵn trên Maven Central; mã băm ghi cứng để tệp bị đổi là dừng
    "windows-amd64": "f9244f7a47415f8b777b6113b59209033de598965340926d992a70dcf3f557ad",
    "darwin-arm64v8": "f8c8cbd962a25a15e918fe094813a9ad48e6c99e0c9e93a1cf98b986cb840dd7",
    "darwin-amd64": "551a49cfc9997905b271bc49e06e5e55f2874e1606d8ff88993700520addab30",
    "linux-amd64": "585c1697098e5fbc8716b26901cdb3a829e6f3be5b5efa13dfe87b7e5cc55f5b",
}
PEOPLE = {
    "nvkd": ("hrm-nhan-vien", "Phạm Văn Bán, nhân viên kinh doanh"), "truongkd": ("hrm-truong-khoi", "Lê Thu Trưởng, trưởng khối kinh doanh"),
    "giamdoc": ("hrm-gd-nhan-su", "Trần Minh Giám, giám đốc nhân sự"), "tonggd": ("hrm-tong-gd", "Bùi Tổng Giám, tổng giám đốc"),
    "hrkd": ("hrm-cv-nhan-su", "Đỗ Thị Nhân, chuyên viên nhân sự"), "cnb": ("hrm-cv-luong", "Ngô Văn Lương, chuyên viên lương"),
    "nvkd2": ("hrm-nhan-vien-2", "Hoàng Thị Hàng, nhân viên kinh doanh"), "nvit": ("hrm-nhan-vien-it", "Vũ Quốc Mã, kỹ sư phần mềm"),
    "quyen1": ("hrm-quan-tri-quyen", "Quản trị quyền"), "quyen2": ("hrm-duyet-quyen", "Người duyệt quyền"), "kiemtoan": ("hrm-kiem-toan", "Kiểm toán"),
}
DEFAULT = ["nvkd", "truongkd", "giamdoc", "tonggd"]


def home() -> Path:
    if h := os.environ.get("HRM_TRIAL_HOME"):
        return Path(h).resolve()
    base = os.environ["LOCALAPPDATA"] if WIN else "~/Library/Application Support" if MAC else "~/.local/share"
    return Path(base).expanduser() / "hrm-thu-nghiem"


HOME = home()
STATE = HOME / "state.json"
# Không kế thừa stdin/stdout: ở chế độ bridge, đó là đường nói chuyện với Claude
QUIET = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL} | ({"creationflags": 0x08000000} if WIN else {})


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def state() -> dict:
    if not STATE.exists():
        sys.exit("Chưa cài. Chạy: uv run --no-dev python deploy/laptop/trial.py")
    return json.loads(STATE.read_text(encoding="utf-8"))


@contextlib.contextmanager
def lock():
    """Claude mở nhiều kết nối cùng lúc; chỉ một tiến trình được bật máy chủ."""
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


def settings(st: dict):
    """Đặt biến môi trường cho mã của hệ thống rồi đọc cấu hình. Đứng ở thư mục riêng để không dính tệp .env của dự án."""
    for k in [k for k in os.environ if k.startswith("HR_")]:
        del os.environ[k]
    os.environ |= {
        "HR_DB_URL": f"postgresql://hr_app:{st['app']}@127.0.0.1:{PG_PORT}/hrm", "HR_DB_ADMIN_URL": f"postgresql://postgres:{st['admin']}@127.0.0.1:{PG_PORT}/hrm",
        "HR_PUBLIC_URL": f"http://localhost:{MCP_PORT}/mcp", "HR_PORT": str(MCP_PORT), "HR_ISSUER": "http://localhost/hrm-thu-nghiem",
        "HR_JWKS_FILE": str(HOME / "keys" / "jwks.json"), "HR_ATTENDANCE_SOURCE": "simulated",
        "HR_OPS_URL": f"http://localhost:{OPS_PORT}", "HR_OPS_PORT": str(OPS_PORT), "HR_OPS_DB_URL": f"postgresql://hr_ops:{st['ops']}@127.0.0.1:{PG_PORT}/hrm",
    }
    os.chdir(HOME)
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


def start_web(st: dict, cmd: str, port: int, path: str) -> None:
    if up(port, path):
        return
    flags = {"creationflags": 0x08000000 | 0x00000200} if WIN else {"start_new_session": True}  # sống tiếp khi cửa sổ này đóng
    with open(HOME / f"{cmd}.log", "ab") as log:
        p = subprocess.Popen([sys.executable, "-X", "utf8", "-c", "from hrm.cli import main; main()", cmd], cwd=HOME, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **flags)
    for _ in range(120):
        if up(port, path):
            (HOME / f"{cmd}.pid").write_text(str(p.pid))
            return
        if p.poll() is not None:
            break
        time.sleep(0.5)
    sys.exit(f"Không bật được '{cmd}'. Xem {HOME / f'{cmd}.log'}")


def start(st: dict):
    with lock():
        cfg = settings(st)
        start_db()
        start_web(st, "serve", MCP_PORT, "/healthz")
    return cfg


def stop() -> None:
    for cmd, port, path in (("serve", MCP_PORT, "/healthz"), ("ops", OPS_PORT, "/health")):
        f = HOME / f"{cmd}.pid"
        if f.exists() and up(port, path):  # không trả lời thì số pid có thể đã thuộc chương trình khác
            os.kill(int(f.read_text()), signal.SIGTERM)
            for _ in range(40):
                if not up(port, path):
                    break
                time.sleep(0.25)
        f.unlink(missing_ok=True)
    if (HOME / "data").exists():
        subprocess.run([pg("pg_ctl"), "stop", "-D", str(HOME / "data"), "-m", "fast"], **QUIET)


def setup(people: list[str]) -> None:
    if not str(HOME).isascii():
        sys.exit(f"Đường dẫn {HOME} có dấu, PostgreSQL không chạy được ở đó. Đặt biến HRM_TRIAL_HOME sang thư mục không dấu, ví dụ C:\\hrm-thu-nghiem.")
    HOME.mkdir(parents=True, exist_ok=True)
    if not WIN:
        HOME.chmod(0o700)
    if not STATE.exists():
        STATE.write_text(json.dumps({k: secrets.token_hex(24) for k in ("admin", "app", "ops")}), encoding="utf-8")
    st = state()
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
    with lock():
        start_db()
        cfg = settings(st)
        import psycopg

        from hrm import cli
        from hrm.storage.db import migrate
        with psycopg.connect(cfg.db_admin_url.rpartition("/")[0] + "/postgres", autocommit=True) as c:
            if not c.execute("SELECT 1 FROM pg_database WHERE datname='hrm'").fetchone():
                c.execute("CREATE DATABASE hrm")
        migrate(cfg.db_admin_url, st["app"], st["ops"])
        if not (HOME / "keys" / "jwks.json").exists():
            cli.dev_keygen(HOME / "keys")
        if not (HOME / "seed.ok").exists():
            say("Nạp dữ liệu mẫu và chấm công giả lập...")
            with psycopg.connect(cfg.db_admin_url) as c:
                seeded = c.execute("SELECT 1 FROM hr.employees LIMIT 1").fetchone()
            if not seeded:
                cli.seed_demo(cfg.db_admin_url)
            today = date.today()
            for a, b in ((60, 31), (30, 0)):
                cli.run_async(cli.etl_attendance(cfg, today - timedelta(days=a), today - timedelta(days=b)))
            (HOME / "seed.ok").touch()
    start(st)
    connect(people)


def desktop_configs() -> list[Path]:
    if WIN:
        # Bản cài kiểu MSIX đọc cấu hình trong thư mục riêng của gói
        dirs = [Path(os.environ["APPDATA"]) / "Claude", *Path(os.environ["LOCALAPPDATA"]).glob("Packages/Claude_*/LocalCache/Roaming/Claude")]
    else:
        dirs = [Path("~/Library/Application Support/Claude" if MAC else "~/.config/Claude").expanduser()]
    return [d / "claude_desktop_config.json" for d in dirs if d.is_dir()]


def edit_config(f: Path, servers: dict) -> None:
    """Chỉ thay các mục của bộ thử này; giữ nguyên mọi thứ khác và để lại bản sao lưu."""
    text = f.read_text(encoding="utf-8-sig") if f.exists() else ""
    try:
        cfg = json.loads(text or "{}")
    except ValueError:
        sys.exit(f"{f} không phải JSON hợp lệ; tôi không sửa. Sửa tệp đó rồi chạy lại.")
    ours = {name for name, _ in PEOPLE.values()}
    kept = {k: v for k, v in cfg.get("mcpServers", {}).items() if k not in ours}
    if text:
        backup = f.with_suffix(".truoc-hrm.json")
        if not backup.exists():
            backup.write_text(text, encoding="utf-8")
    cfg["mcpServers"] = kept | servers
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(f)


def connect(people: list[str]) -> None:
    env = {"HRM_TRIAL_HOME": str(HOME)}
    script = str(Path(__file__).resolve())
    servers = {PEOPLE[p][0]: {"command": sys.executable, "args": ["-X", "utf8", script, "bridge", p], "env": env} for p in people}
    files = desktop_configs()
    for f in files:
        edit_config(f, servers)
    print("\nHệ thống đang chạy với dữ liệu mẫu. Các vai đã nối:")
    for p in people:
        print(f"  {PEOPLE[p][0]:<20} {PEOPLE[p][1]}")
    if files:
        print("\nClaude Desktop: THOÁT HẲN (biểu tượng ở khay hệ thống > Quit) rồi mở lại.\nMỗi cuộc trò chuyện chỉ bật MỘT vai trong menu công cụ, để không lẫn người.")
    else:
        print("\nKhông thấy Claude Desktop trên máy. Cài từ https://claude.ai/download, mở một lần, rồi chạy lại lệnh này.")
    print("\nDùng Claude Code thì chạy, ví dụ:")
    s = servers[PEOPLE[people[0]][0]]
    print(f'  claude mcp add {PEOPLE[people[0]][0]} --scope user -e "HRM_TRIAL_HOME={HOME}" -- "{s["command"]}" ' + " ".join(f'"{a}"' for a in s["args"]))
    print('\nHỏi thử: "Tôi là ai và làm được gì trong hệ thống nhân sự?"')


async def bridge(cfg, person: str) -> None:
    """Claude Desktop (stdin/stdout) <-> máy chủ MCP (HTTP) dưới danh nghĩa một người dùng mẫu."""
    import anyio
    import httpx2
    from mcp.client.streamable_http import streamable_http_client
    from mcp.server.stdio import stdio_server

    from hrm.cli import dev_token

    async def pump(src, dst, scope):
        async for m in src:
            if isinstance(m, Exception):
                say(f"Bỏ qua một tin hỏng: {type(m).__name__}")
            else:
                await dst.send(m)
        scope.cancel()

    token = dev_token(cfg, f"demo-{person}", hours=24 * 30, d=HOME / "keys")
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=httpx2.Timeout(30, read=300), trust_env=False) as http:
        async with stdio_server() as (from_claude, to_claude), streamable_http_client(cfg.public_url, http_client=http, keep_open_on_network_error=True) as (from_hrm, to_hrm):
            async with anyio.create_task_group() as tg:
                tg.start_soon(pump, from_claude, to_hrm, tg.cancel_scope)
                tg.start_soon(pump, from_hrm, to_claude, tg.cancel_scope)


def main() -> None:
    p = argparse.ArgumentParser(description="Chạy thử hệ thống nhân sự trên laptop")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("setup", help="Cài, chạy và nối vào Claude Desktop (mặc định)")
    s.add_argument("--as", dest="people", nargs="+", choices=PEOPLE, default=DEFAULT, help="Các vai muốn nối")
    for name, text in (("start", "Bật lại"), ("stop", "Tắt"), ("ops", "Mở màn hình vận hành"), ("remove", "Gỡ hết, kể cả dữ liệu thử")):
        sub.add_parser(name, help=text)
    sub.add_parser("bridge").add_argument("person", choices=PEOPLE)
    a = p.parse_args()
    if a.cmd in (None, "setup"):
        setup(getattr(a, "people", DEFAULT))
    elif a.cmd == "start":
        start(state())
        print("Đang chạy.")
    elif a.cmd == "stop":
        state()
        stop()
        print("Đã tắt. Claude Desktop sẽ tự bật lại khi cần.")
    elif a.cmd == "ops":
        cfg = start(state())
        with lock():
            start_web(state(), "ops", OPS_PORT, "/health")
        from hrm.cli import dev_token
        print(f"Mở {cfg.ops_url} rồi dán mã đăng nhập:\n\n{dev_token(cfg, 'demo-vanhanh', d=HOME / 'keys')}\n")
    elif a.cmd == "remove":
        state()  # chỉ xoá thư mục do chính bộ cài này tạo
        for f in desktop_configs():
            if f.exists():
                edit_config(f, {})
        stop()
        time.sleep(1)
        shutil.rmtree(HOME)
        print(f"Đã xoá {HOME} và gỡ khỏi Claude Desktop. Hãy thoát hẳn và mở lại Claude Desktop.")
    elif a.cmd == "bridge":
        cfg = start(state())
        asyncio.run(bridge(cfg, a.person))


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    main()
