"""Phiên nghiệp vụ: danh tính + quyền của người gọi, gắn với một transaction."""

from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection


class DomainError(Exception):
    """Lỗi nghiệp vụ, thông báo an toàn để trả cho người dùng."""

    outcome = "invalid"


class Denied(DomainError):
    outcome = "denied"


NOT_FOUND = "Không tìm thấy, hoặc nằm ngoài phạm vi dữ liệu bạn được phép."


@dataclass
class Session:
    conn: AsyncConnection
    user_id: UUID
    username: str
    display_name: str
    employee_id: UUID | None
    today: date  # theo múi giờ công ty
    grants: list[dict[str, Any]] = field(default_factory=list)

    @property
    def permissions(self) -> set[str]:
        return {g["permission"] for g in self.grants}

    def require(self, permission: str) -> None:
        """Quyền chức năng. Phạm vi dữ liệu do RLS và các hàm hr.can*/visible_* quyết định."""
        if permission not in self.permissions:
            raise Denied(f"Bạn không có quyền chức năng '{permission}'.")

    async def all(self, q: str, *a: Any) -> list[dict]:
        return await (await self.conn.execute(q, a)).fetchall()

    async def one(self, q: str, *a: Any) -> dict | None:
        return await (await self.conn.execute(q, a)).fetchone()

    async def run(self, q: str, *a: Any) -> int:
        return (await self.conn.execute(q, a)).rowcount

    async def employee(self, code: str, permission: str = "employee.read") -> dict:
        """Tìm nhân viên theo mã, chỉ khi `permission` phủ tới người đó."""
        self.require(permission)
        row = await self.one(
            "SELECT * FROM hr.employees WHERE code = %s AND id IN (SELECT hr.visible_employees(%s))",
            code.strip().upper(), permission)
        if not row:
            raise Denied(f"Nhân viên {code}: {NOT_FOUND}")
        return row

    async def unit(self, code: str) -> dict:
        row = await self.one("SELECT * FROM hr.org_units WHERE code = %s", code.strip().upper())
        if not row:
            raise DomainError(f"Không có đơn vị mã {code}.")
        return row


async def open_session(conn: AsyncConnection, external_id: str) -> Session | None:
    """Quyền truy cập: chỉ tài khoản đã cấp, đang mở và chưa nghỉ việc mới có phiên."""
    row = await (await conn.execute("SELECT *, current_date AS today FROM hr.begin_session(%s)", (external_id,))).fetchone()
    if not row:
        return None
    s = Session(conn, row["user_id"], row["username"], row["display_name"], row["employee_id"], row["today"])
    s.grants = await s.all("SELECT * FROM hr.my_grants()")
    return s
