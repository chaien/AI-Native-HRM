"""Kết nối PostgreSQL và chạy migration."""

from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

MIGRATIONS = Path(__file__).parent / "migrations"


def make_pool(url: str, timezone: str = "Asia/Ho_Chi_Minh") -> AsyncConnectionPool:
    # jit=off: câu truy vấn ngắn và nhiều, biên dịch JIT tốn hơn phần nó tiết kiệm
    return AsyncConnectionPool(url, min_size=1, max_size=10, open=False,
                               kwargs={"row_factory": dict_row, "options": f"-c timezone={timezone} -c jit=off"})


def migrate(admin_url: str, app_password: str | None = None, ops_password: str | None = None, auth_password: str | None = None) -> list[str]:
    """Tạo role, schema và áp các migration còn thiếu. Trả về danh sách tệp đã áp."""
    applied = []
    with psycopg.connect(admin_url) as conn:
        for role, opts in (("hr_owner", "NOLOGIN"), ("hr_app", "LOGIN"), ("hr_ops", "LOGIN"), ("hr_auth", "LOGIN")):
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                conn.execute(f"CREATE ROLE {role} {opts}")  # hằng số trong mã, không phải đầu vào
        for role, password in (("hr_app", app_password), ("hr_ops", ops_password), ("hr_auth", auth_password)):
            if password:
                conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))
        conn.execute("GRANT hr_owner TO CURRENT_USER")
        conn.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
        conn.execute("CREATE SCHEMA IF NOT EXISTS hr AUTHORIZATION hr_owner")
        conn.execute("SET ROLE hr_owner")
        conn.execute("CREATE TABLE IF NOT EXISTS hr.schema_migrations(name text PRIMARY KEY, at timestamptz DEFAULT now())")
        done = {r[0] for r in conn.execute("SELECT name FROM hr.schema_migrations")}
        for f in sorted(MIGRATIONS.glob("*.sql")):
            if f.name not in done:
                conn.execute(f.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO hr.schema_migrations(name) VALUES (%s)", (f.name,))
                applied.append(f.name)
    return applied
