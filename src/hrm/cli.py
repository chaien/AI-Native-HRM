"""Lệnh vận hành: hrm migrate | bootstrap-user | check | set-password | serve | ops | login | etl-attendance | purge | dev-keygen | dev-token | seed-demo"""

import argparse
import asyncio
import json
import os
import secrets
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import psycopg

from hrm.config import Settings

DEV = Path(".dev")


def _admin(cfg: Settings) -> str:
    if not cfg.db_admin_url:
        sys.exit("Cần HR_DB_ADMIN_URL (tài khoản quản trị database).")
    return cfg.db_admin_url


def bootstrap_user(url: str, username: str, external_id: str, name: str, roles: list[str]) -> None:
    """Đường duy nhất tạo quyền ngoài MCP: khởi tạo ban đầu và cứu hộ. Có ghi nhật ký."""
    with psycopg.connect(url) as c:
        uid = c.execute(
            """INSERT INTO hr.users(username, external_id, display_name) VALUES (%s,%s,%s)
               ON CONFLICT (username) DO UPDATE SET external_id=excluded.external_id, status='active' RETURNING id""",
            (username.lower(), external_id, name)).fetchone()[0]
        for r in roles:
            c.execute("INSERT INTO hr.user_roles(user_id, role_code) VALUES (%s,%s) ON CONFLICT DO NOTHING", (uid, r))
        c.execute("INSERT INTO hr.audit_log(tool, args, outcome) VALUES ('cli:bootstrap-user', %s, 'ok')",
                  (json.dumps({"username": username, "roles": roles}),))


def set_password(url: str, login: str) -> str:
    """Cấp mật khẩu tạm (72 giờ, phải đổi khi đăng nhập) cho tài khoản HRM có external_id 'local:<login>'. Có ghi nhật ký."""
    from hrm.login.passwords import hash_password

    temp, login = secrets.token_urlsafe(12), login.strip().lower()
    with psycopg.connect(url) as c:
        u = c.execute("SELECT id FROM hr.users WHERE external_id=%s", (f"local:{login}",)).fetchone()
        if not u:
            sys.exit(f"Không có tài khoản HRM '{login}'. Tạo tài khoản với external_id = local:{login} trước.")
        c.execute("""INSERT INTO hr.local_credentials(user_id, password_hash, temporary, expires_at) VALUES (%s,%s,true,now() + interval '72 hours')
                     ON CONFLICT (user_id) DO UPDATE SET password_hash=excluded.password_hash, temporary=true, expires_at=excluded.expires_at, changed_at=now()""",
                  (u[0], hash_password(temp)))
        c.execute("DELETE FROM hr.auth_sessions WHERE subject=%s", (f"local:{login}",))
        c.execute("INSERT INTO hr.audit_log(tool, args, outcome) VALUES ('cli:set-password', %s, 'ok')", (json.dumps({"login": login}),))
    return temp


def purge(cfg: Settings, apply: bool) -> dict[str, int]:
    """Xoá giá trị cá nhân trong các yêu cầu đã xử lý quá thời hạn. Không có `apply` thì chỉ đếm."""
    if cfg.retention_days is None:
        sys.exit("Cần HR_RETENTION_DAYS: số ngày giữ dữ liệu, do nhân sự và pháp chế quyết định.")
    with psycopg.connect(_admin(cfg)) as c:
        c.execute("SET ROLE hr_owner")
        out = dict(c.execute("SELECT * FROM hr.purge_personal_data(%s,%s)", (cfg.retention_days, apply)).fetchall())
        if apply:
            c.execute("INSERT INTO hr.audit_log(tool, args, outcome) VALUES ('cli:purge', %s, 'ok')", (json.dumps({"days": cfg.retention_days} | out),))
    return out


async def etl_attendance(cfg: Settings, from_date, to_date) -> dict:
    """ETL chạy theo lịch (cron). Dùng tài khoản máy, chịu cùng RLS và nhật ký như người dùng."""
    from hrm.domain.attendance import sync
    from hrm.domain.context import DomainError, open_session
    from hrm.integrations.attendance_source import make_source
    from hrm.mcp_layer.gateway import plain
    from hrm.storage.db import make_pool

    async with make_pool(cfg.db_url, cfg.timezone) as pool, pool.connection() as conn:
        s = await open_session(conn, cfg.etl_identity)
        if not s:
            raise DomainError(f"Chưa có tài khoản '{cfg.etl_identity}' với vai trò ETL_SERVICE (dùng hrm bootstrap-user).")
        to_date = to_date or s.today
        try:
            out = plain(await sync(s, make_source(cfg), from_date or to_date - timedelta(days=2), to_date))
        except DomainError as e:  # thông báo an toàn, để màn hình vận hành hiện được lý do
            await conn.rollback()
            await open_session(conn, cfg.etl_identity)
            await conn.execute("INSERT INTO hr.audit_log(user_id, external_id, client_id, tool, args, outcome, detail) VALUES (%s,%s,'cli','cli:etl-attendance','{}','error',%s)",
                               (s.user_id, cfg.etl_identity, str(e)))
            await conn.commit()
            raise
        await conn.execute("INSERT INTO hr.audit_log(user_id, external_id, client_id, tool, args, outcome) VALUES (%s,%s,'cli','cli:etl-attendance',%s,'ok')",
                           (s.user_id, cfg.etl_identity, json.dumps({k: out[k] for k in ("from_date", "to_date", "source", "loaded")})))
        return out


# psycopg bất đồng bộ không chạy được trên vòng lặp Proactor, mặc định của Windows
LOOP = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto"


def run_async(coro):
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as r:
        return r.run(coro)


def dev_keygen(d: Path = DEV) -> None:
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    d.mkdir(exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
    fd = os.open(d / "private.pem", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    jwk = json.loads(RSAAlgorithm.to_jwk(key.public_key())) | {"kid": "dev", "alg": "RS256", "use": "sig"}
    (d / "jwks.json").write_text(json.dumps({"keys": [jwk]}))


def dev_token(cfg: Settings, external_id: str, hours: float = 8, d: Path = DEV, **over) -> str:
    import jwt

    now = int(time.time())
    claims = {"iss": cfg.issuer, "aud": cfg.token_audience, cfg.identity_claim: external_id, "iat": now,
              "exp": now + int(hours * 3600), "client_id": "dev-cli"} | ({"scope": " ".join(cfg.scopes)} if cfg.scopes else {}) | over
    return jwt.encode(claims, (d / "private.pem").read_text(), algorithm="RS256", headers={"kid": "dev"})


def seed_demo(url: str) -> None:
    """Dữ liệu mẫu, KHÔNG dùng cho môi trường thật. external_id = 'demo-<username>'."""
    with psycopg.connect(url) as c:
        if c.execute("SELECT 1 FROM hr.employees LIMIT 1").fetchone():
            sys.exit("Database đã có nhân viên; không nạp dữ liệu mẫu.")
        units = {}
        for code, name, parent in [("CTY", "Công ty", None), ("KD", "Khối Kinh doanh", "CTY"), ("KD1", "Phòng Kinh doanh 1", "KD"),
                                   ("CNTT", "Khối Công nghệ", "CTY"), ("NS", "Phòng Nhân sự", "CTY")]:
            units[code] = c.execute("INSERT INTO hr.org_units(code,name,parent_id) VALUES (%s,%s,%s) RETURNING id",
                                    (code, name, units.get(parent))).fetchone()[0]
        # Việc chuẩn bị máy tính giao cho khối Công nghệ
        c.execute("UPDATE hr.checklist_template_tasks SET assignee='unit', assignee_unit_id=%s WHERE template_code='CHUAN' AND position=3",
                  (units["CNTT"],))
        ids: dict[str, object] = {}
        people = [  # username, tên, chức danh, đơn vị, quản lý, vai trò thêm (kèm đơn vị mốc)
            ("giamdoc", "Trần Minh Giám", "Giám đốc nhân sự", "NS", None, [("HR_DIRECTOR", None), ("MANAGER", None)]),
            ("truongkd", "Lê Thu Trưởng", "Trưởng khối kinh doanh", "KD", "giamdoc", [("MANAGER", None)]),
            ("nvkd", "Phạm Văn Bán", "Chuyên viên kinh doanh", "KD1", "truongkd", []),
            ("nvkd2", "Hoàng Thị Hàng", "Chuyên viên kinh doanh", "KD1", "truongkd", []),
            ("nvit", "Vũ Quốc Mã", "Kỹ sư phần mềm", "CNTT", "giamdoc", []),
            ("hrkd", "Đỗ Thị Nhân", "Chuyên viên nhân sự", "NS", "giamdoc", [("HR_STAFF", "KD")]),
            ("cnb", "Ngô Văn Lương", "Chuyên viên lương thưởng", "NS", "giamdoc", [("CNB", None)]),
            ("tonggd", "Bùi Tổng Giám", "Tổng giám đốc", "CTY", None, [("CEO", None), ("MANAGER", None)])]
        for i, (u, name, title, unit, mgr, roles) in enumerate(people):
            n = c.execute("SELECT nextval('hr.employee_code_seq')").fetchone()[0]
            eid = ids[u] = c.execute(
                """INSERT INTO hr.employees(code,full_name,work_email,job_title,org_unit_id,manager_id,hire_date)
                   VALUES (%s,%s,%s,%s,%s,%s,'2024-01-15') RETURNING id""",
                (f"NV{n:05d}", name, f"{u}@example.com", title, units[unit], ids.get(mgr))).fetchone()[0]
            c.execute("INSERT INTO hr.employee_personal(employee_id,phone,date_of_birth) VALUES (%s,%s,'1990-01-01')", (eid, f"09000000{i:02d}"))
            c.execute("INSERT INTO hr.employee_identity(employee_id,national_id,bank_name,bank_account) VALUES (%s,%s,'Ngân hàng mẫu',%s)",
                      (eid, f"0000000000{i:02d}", f"1000{i:04d}"))
            c.execute("INSERT INTO hr.users(username,external_id,display_name,employee_id) VALUES (%s,%s,%s,%s)", (u, f"demo-{u}", name, eid))
            for role, anchor in [("EMPLOYEE", None), *roles]:
                c.execute("""INSERT INTO hr.user_roles(user_id,role_code,org_unit_id) SELECT id,%s,%s FROM hr.users WHERE username=%s""",
                          (role, units.get(anchor), u))
        c.execute("UPDATE hr.employees SET manager_id=%s WHERE id=%s", (ids["tonggd"], ids["giamdoc"]))
    for u, name, role in [("quyen1", "Quản trị quyền", "ACCESS_ADMIN"), ("quyen2", "Duyệt quyền", "ACCESS_APPROVER"),
                          ("kiemtoan", "Kiểm toán", "AUDITOR"), ("vanhanh", "Vận hành", "OPERATOR")]:
        bootstrap_user(url, u, f"demo-{u}", name, [role])
    bootstrap_user(url, "svc-etl", "svc-etl", "Dịch vụ ETL chấm công", ["ETL_SERVICE"])
    # Lương ban đầu, gắn với yêu cầu "nạp dữ liệu" có đủ hai người
    with psycopg.connect(url) as c:
        for i, eid in enumerate(ids.values()):
            rid = c.execute(
                """INSERT INTO hr.change_requests(kind,target_employee_id,summary,payload,reason,status,requested_by,decided_by,decided_at)
                   SELECT 'compensation_change',%s,'Nạp dữ liệu mẫu','{}','Nạp dữ liệu mẫu','approved',a.id,b.id,now()
                   FROM hr.users a, hr.users b WHERE a.username='cnb' AND b.username='giamdoc' RETURNING id""", (eid,)).fetchone()[0]
            c.execute("INSERT INTO hr.compensation(employee_id,base_salary,allowance,effective_from,change_request_id) VALUES (%s,%s,1000000,'2024-01-15',%s)",
                      (eid, 20_000_000 + i * 1_000_000, rid))
            c.execute("""INSERT INTO hr.contracts(contract_no,employee_id,contract_type,start_date,created_by)
                         SELECT 'HD-' || code, id, 'indefinite', hire_date, (SELECT id FROM hr.users WHERE username='hrkd') FROM hr.employees WHERE id=%s""", (eid,))


def main() -> None:
    p = argparse.ArgumentParser(prog="hrm")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="Tạo/cập nhật database (đặt mật khẩu hr_app, hr_ops, hr_auth từ HR_APP_DB_PASSWORD, HR_OPS_DB_PASSWORD, HR_AUTH_DB_PASSWORD)")
    b = sub.add_parser("bootstrap-user", help="Tạo tài khoản quản trị quyền đầu tiên (cần ít nhất hai người)")
    b.add_argument("username")
    b.add_argument("--external-id", required=True)
    b.add_argument("--name", required=True)
    b.add_argument("--role", action="append", required=True)
    sub.add_parser("serve", help="Chạy máy chủ MCP")
    sub.add_parser("ops", help="Chạy màn hình vận hành (trang web chỉ xem, tách khỏi MCP)")
    sub.add_parser("login", help="Chạy trang đăng nhập bằng tên và mật khẩu (bản triển khai nội bộ)")
    w = sub.add_parser("set-password", help="Cấp mật khẩu tạm cho một tài khoản riêng của HRM")
    w.add_argument("login", help="Phần sau 'local:' trong external_id")
    g = sub.add_parser("agent-token", help="In mã cho agent đo CPU, RAM, ổ đĩa của một máy chủ")
    g.add_argument("server", help="Tên máy hiện trên màn hình vận hành: chữ thường, số, dấu gạch")
    e = sub.add_parser("etl-attendance", help="Đồng bộ chấm công (đặt lịch bằng cron); mặc định 3 ngày gần nhất")
    e.add_argument("--from", dest="from_date", type=date.fromisoformat)
    e.add_argument("--to", dest="to_date", type=date.fromisoformat)
    r = sub.add_parser("purge", help="Đếm dữ liệu cá nhân quá thời hạn HR_RETENTION_DAYS trong các yêu cầu đã xử lý")
    r.add_argument("--apply", action="store_true", help="Xoá thật, không hoàn tác được")
    k = sub.add_parser("check", help="Soát cấu hình trước khi mở cho người dùng thật")
    k.add_argument("--token-stdin", action="store_true", help="Kiểm một access token đọc từ stdin")
    sub.add_parser("dev-keygen", help="Tạo khoá ký token để phát triển")
    t = sub.add_parser("dev-token", help="Phát token phát triển cho một external_id")
    t.add_argument("external_id")
    t.add_argument("--hours", type=float, default=8)
    sub.add_parser("seed-demo", help="Nạp dữ liệu mẫu")
    a = p.parse_args()
    cfg = Settings()

    if a.cmd == "migrate":
        from hrm.storage.db import migrate
        print("Đã áp:", migrate(_admin(cfg), os.environ.get("HR_APP_DB_PASSWORD"), os.environ.get("HR_OPS_DB_PASSWORD"), os.environ.get("HR_AUTH_DB_PASSWORD")) or "không có gì mới")
    elif a.cmd == "bootstrap-user":
        bootstrap_user(_admin(cfg), a.username, a.external_id, a.name, a.role)
    elif a.cmd == "serve":
        import uvicorn

        from hrm.mcp_layer.server import build_app
        try:
            app = build_app(cfg)
        except RuntimeError as err:
            sys.exit(str(err))
        uvicorn.run(app, host=cfg.host, port=cfg.port, loop=LOOP)
    elif a.cmd == "ops":
        import uvicorn

        from hrm.ops.web import build_ops_app
        try:
            app = build_ops_app(cfg)
        except RuntimeError as err:
            sys.exit(str(err))
        uvicorn.run(app, host=cfg.host, port=cfg.ops_port, loop=LOOP)
    elif a.cmd == "login":
        import uvicorn

        from hrm.login.web import build_login_app
        try:
            app = build_login_app(cfg)
        except RuntimeError as err:
            sys.exit(str(err))
        uvicorn.run(app, host=cfg.host, port=cfg.auth_port, loop=LOOP, access_log=False)  # địa chỉ có tham số đăng nhập
    elif a.cmd == "set-password":
        print(f"Mật khẩu tạm, dùng trong 72 giờ: {set_password(_admin(cfg), a.login)}\nĐưa trực tiếp cho người dùng, không gửi qua Claude.")
    elif a.cmd == "agent-token":
        from hrm.ops.service import SERVER_NAME, agent_token
        if not cfg.ops_agent_key or not SERVER_NAME.fullmatch(a.server):
            sys.exit("Cần HR_OPS_AGENT_KEY, và tên máy chỉ gồm chữ thường, số, dấu chấm, gạch.")
        print(agent_token(cfg.ops_agent_key, a.server))
    elif a.cmd == "etl-attendance":
        from hrm.domain.context import DomainError
        try:
            out = run_async(etl_attendance(cfg, a.from_date, a.to_date))
        except (DomainError, ValueError) as err:
            sys.exit(str(err))
        print(json.dumps(out, ensure_ascii=False))
        # Thoát lỗi để bộ lập lịch cảnh báo; hôm nay có thể chỉ là chưa tới giờ làm
        if any(d < out["to_date"] for d in out["days_without_data"]):
            sys.exit(out["warning"])
    elif a.cmd == "purge":
        out = purge(cfg, a.apply)
        print(("Đã xoá: " if a.apply else "Sẽ xoá (chưa xoá gì; thêm --apply để xoá thật): ") + (json.dumps(out) if out else "không có gì quá hạn"))
    elif a.cmd == "check":
        from hrm import preflight
        bad = 0
        for level, text in preflight.token(cfg, sys.stdin.read().strip()) if a.token_stdin else preflight.run(cfg):
            print(f"[{level}] {text}")
            bad += level == "LỖI"
        sys.exit(1 if bad else 0)
    elif a.cmd == "dev-keygen":
        dev_keygen()
    elif a.cmd == "dev-token":
        print(dev_token(cfg, a.external_id, a.hours))
    elif a.cmd == "seed-demo":
        seed_demo(_admin(cfg))
