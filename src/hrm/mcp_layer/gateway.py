"""Cổng duy nhất từ MCP vào nghiệp vụ.

Mỗi lần gọi tool: xác thực -> mở phiên (quyền truy cập) -> kiểm quyền chức năng ->
chạy nghiệp vụ dưới RLS (quyền dữ liệu) -> ghi nhật ký. Tất cả trong một transaction.
"""

import inspect
import logging
from collections.abc import Callable
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from hrm.domain.context import Denied, DomainError, Session, open_session
from hrm.ratelimit import Limiter

log = logging.getLogger(__name__)

# Chỉ các tham số này được ghi nguyên văn vào nhật ký; còn lại ghi "***"
AUDIT_CLEAR = {
    "employee_code", "unit_code", "role_codes", "parent_code", "new_parent_code", "manager_code", "include", "status", "limit", "offset",
    "request_id", "leave_id", "decision", "leave_type", "start_date", "end_date", "year", "username", "role_code", "permission",
    "tool", "outcome", "since", "until", "kind", "within_days", "effective_from", "last_day", "valid_from", "valid_to",
    "include_terminated", "contract_no", "contract_type", "code", "hire_date", "day", "template_code", "task_id", "action", "result", "assignee", "due_date", "required", "view", "work_date", "from_date", "to_date",
    "month", "start_time", "end_time", "shift_code", "employee_codes", "overtime_id", "only_issues", "paid_on", "dependent_id", "from_month", "to_month",
    "cycle", "self_due", "manager_due", "move_id", "team_codes", "grade", "step", "successor_code", "item_id", "category", "only_open",
    "mode", "remove_codes", "expected_rows"}

NO_ACCOUNT = ("Bạn đã đăng nhập nhưng chưa được cấp quyền truy cập hệ thống nhân sự (hoặc tài khoản bị khoá/đã nghỉ việc). "
              "Hãy liên hệ quản trị quyền.")


def plain(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (date, datetime, time)):
        return v.isoformat()
    return str(v) if isinstance(v, UUID) else v


def db_error(e: psycopg.Error) -> DomainError | None:
    """Đổi lỗi ràng buộc của database thành thông báo an toàn (không lộ giá trị)."""
    if e.sqlstate == "HR001":  # thông báo nghiệp vụ do chính database của hệ thống đưa ra
        return DomainError(e.diag.message_primary)
    if isinstance(e, psycopg.errors.InsufficientPrivilege):
        return Denied("Thao tác nằm ngoài phạm vi quyền của bạn.")
    if isinstance(e, psycopg.errors.ExclusionViolation):
        what = {"leave_no_overlap": "một đơn nghỉ khác đang chờ hoặc đã duyệt", "shift_no_overlap": "một phân ca khác",
                "overtime_no_overlap": "một yêu cầu làm thêm giờ khác của cùng nhân viên"}.get(e.diag.constraint_name, "bản ghi khác")
        return DomainError(f"Trùng thời gian với {what}.")
    if isinstance(e, psycopg.errors.UniqueViolation):
        return DomainError("Dữ liệu bị trùng với bản ghi đã có.")
    if isinstance(e, (psycopg.errors.CheckViolation, psycopg.errors.ForeignKeyViolation, psycopg.errors.NotNullViolation)):
        return DomainError(f"Dữ liệu không hợp lệ (ràng buộc {e.diag.constraint_name or e.diag.column_name}).")
    return None


class HrServer(MCPServer):
    """MCPServer chỉ liệt kê những tool mà người gọi có quyền chức năng."""

    def __init__(self, pool: AsyncConnectionPool, *, per_minute: int, per_hour: int, **kw: Any):
        super().__init__("hrm", **kw)
        self.pool = pool
        self.limits = (Limiter(per_minute, 60), Limiter(per_hour, 3600))
        self.tool_perms: dict[str, tuple[str, ...]] = {}

    async def call_tool(self, *a: Any, **kw: Any):
        try:
            return await super().call_tool(*a, **kw)
        except ToolError as e:  # bỏ tiền tố tiếng Anh mà SDK thêm vào thông báo của chúng ta
            if type(e.__cause__) is ToolError:
                raise e.__cause__ from None
            raise

    async def list_tools(self):
        tools = await super().list_tools()
        tok = get_access_token()
        perms: set[str] = set()
        if tok and tok.subject:
            async with self.pool.connection() as conn:
                s = await open_session(conn, tok.subject)
                perms = s.permissions if s else set()
                if s is None:
                    return [t for t in tools if t.name == "whoami"]
        return [t for t in tools if not self.tool_perms[t.name] or perms & set(self.tool_perms[t.name])]

    def hr_tool(self, name: str, title: str, *any_of: str, read: bool = False, destructive: bool = False) -> Callable:
        """Đăng ký tool. `any_of`: cần ít nhất một trong các quyền chức năng; để trống = mọi tài khoản."""
        def deco(fn: Callable) -> Callable:
            async def call(**args: Any) -> Any:
                return await self._invoke(name, any_of, fn, args)
            sig = inspect.signature(fn)
            params = list(sig.parameters.values())[1:]  # bỏ Session khỏi schema gửi cho Claude
            call.__signature__ = sig.replace(parameters=params, return_annotation=inspect.Signature.empty)
            call.__annotations__ = {p.name: p.annotation for p in params}
            call.__name__ = name
            self.tool_perms[name] = any_of
            self.add_tool(call, name=name, title=title, description=inspect.cleandoc(fn.__doc__ or title), structured_output=False,
                          annotations=ToolAnnotations(title=title, read_only_hint=read, destructive_hint=destructive,
                                                      open_world_hint=False))
            return fn
        return deco

    async def _invoke(self, name: str, any_of: tuple[str, ...], fn: Callable, args: dict[str, Any]) -> Any:
        tok = get_access_token()
        if not tok or not tok.subject:
            raise ToolError("Chưa đăng nhập.")
        given = {k: v for k, v in args.items() if v is not None}
        logged = {k: plain(v) if k in AUDIT_CLEAR else "***" for k, v in given.items()}

        async def audit(conn, s: Session | None, outcome: str, detail: str | None = None) -> None:
            await conn.execute(
                "INSERT INTO hr.audit_log(user_id, external_id, client_id, tool, args, outcome, detail) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (s.user_id if s else None, tok.subject, tok.client_id, name, Jsonb(logged), outcome, detail))

        for limiter in self.limits:
            if (hit := limiter.hit(tok.subject)) != "ok":
                text = f"Gọi quá nhanh: tối đa {limiter.limit} lần trong {limiter.seconds // 60} phút. Hãy chờ rồi thử lại."
                if hit == "first":  # một dòng nhật ký cho mỗi đợt, không để chính nhật ký bị làm ngập
                    log.warning("Vượt giới hạn tần suất khi gọi tool %s", name)
                    async with self.pool.connection() as conn:
                        await audit(conn, await open_session(conn, tok.subject), "denied", text)
                raise ToolError(text)

        try:
            async with self.pool.connection() as conn:  # commit khi thoát êm, rollback khi có lỗi
                s = await open_session(conn, tok.subject)
                if not s:
                    raise Denied(f"{NO_ACCOUNT} Mã định danh của bạn: {tok.subject}")
                if any_of and not s.permissions & set(any_of):
                    raise Denied(f"Bạn không có quyền chức năng cần thiết ({' hoặc '.join(any_of)}).")
                result = plain(await fn(s, **args))
                # Không ghi được nhật ký thì cũng không trả dữ liệu và không lưu thay đổi
                await audit(conn, s, "ok")
            return result
        except Exception as e:
            err = e if isinstance(e, DomainError) else db_error(e) if isinstance(e, psycopg.Error) else None
            async with self.pool.connection() as conn:
                s = await open_session(conn, tok.subject)
                await audit(conn, s, err.outcome if err else "error", str(err) if err else type(e).__name__)
            if err:
                raise ToolError(str(err)) from None
            log.exception("Lỗi khi chạy tool %s", name)
            raise ToolError("Lỗi hệ thống; thao tác chưa được thực hiện.") from None
