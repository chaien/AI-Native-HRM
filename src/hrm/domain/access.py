"""Quản trị quyền truy cập, vai trò, quyền chức năng và phạm vi dữ liệu; nhật ký."""

import re
from datetime import date, datetime
from uuid import uuid4

from . import changes
from .context import Denied, DomainError, Session


async def _user(s: Session, username: str) -> dict:
    u = await s.one("SELECT * FROM hr.users WHERE username=%s", username.strip().lower())
    if not u:
        raise DomainError(f"Không có tài khoản '{username}'.")
    return u


async def _role(s: Session, code: str) -> dict:
    r = await s.one("SELECT * FROM hr.roles WHERE code=%s", code.strip().upper())
    if not r:
        raise DomainError(f"Không có vai trò '{code}'.")
    return r


async def _unit_id(s: Session, code: str | None):
    return (await s.unit(code))["id"] if code else None


def _external_id(text: str) -> str:
    text = text.strip()
    if not text.lower().startswith("local:"):
        return text
    if not re.fullmatch(r"local:[a-z0-9._-]{1,64}", text.lower()):
        raise DomainError("Tài khoản riêng của HRM có dạng local:<tên đăng nhập>, tên chỉ gồm chữ không dấu, số, dấu chấm, gạch.")
    return text.lower()


async def users(s: Session, query: str | None, limit: int) -> list[dict]:
    s.require("access.read")
    return await s.all(
        """SELECT u.username, u.display_name, u.status, hr.employee_label(u.employee_id) AS employee,
             (SELECT array_agg(role_code ORDER BY role_code) FROM hr.user_roles r WHERE r.user_id=u.id) AS roles
           FROM hr.users u WHERE %s::text IS NULL OR strpos(lower(u.username||' '||u.display_name), lower(%s)) > 0
           ORDER BY username LIMIT %s""", query, query, limit)


async def user_detail(s: Session, username: str) -> dict:
    s.require("access.read")
    u = await _user(s, username)
    return {
        "username": u["username"], "display_name": u["display_name"], "status": u["status"], "external_id": u["external_id"],
        "assignments": await s.all(
            """SELECT r.role_code, r.org_unit_id, r.valid_from, r.valid_to FROM hr.user_roles r
               WHERE r.user_id=%s ORDER BY role_code""", u["id"]),
        "effective_grants_today": await s.all(
            """SELECT permission, scope, array_agg(DISTINCT role_code) AS via_roles
               FROM hr.access_grants_of(%s) GROUP BY 1,2 ORDER BY 1,2""", u["id"])}


async def check(s: Session, username: str, permission: str, employee_code: str | None) -> dict:
    """Giải thích vì sao một người có/không có quyền trên một nhân viên."""
    s.require("access.read")
    u = await _user(s, username)
    p = await s.one("SELECT * FROM hr.permissions WHERE code=%s", permission)
    if not p:
        raise DomainError(f"Không có quyền '{permission}'.")
    g = await s.all("SELECT role_code, scope FROM hr.access_grants_of(%s) WHERE permission=%s", u["id"], permission)
    allowed = bool(g)
    if g and p["employee_scoped"]:
        if not employee_code:
            raise DomainError("Quyền này áp trên từng nhân viên; hãy nêu employee_code.")
        e = await s.one("SELECT * FROM hr.access_find_employee(%s)", employee_code.strip().upper())
        if not e:
            raise DomainError(f"Không có nhân viên {employee_code}.")
        allowed = (await s.one("SELECT hr.access_check(%s,%s,%s) AS ok", u["id"], permission, e["id"]))["ok"]
    return {"username": u["username"], "permission": permission, "employee": employee_code, "allowed": allowed,
            "granted_by": g, "explanation": "Có quyền." if allowed else
            ("Có quyền chức năng nhưng nhân viên này ngoài phạm vi dữ liệu." if g else "Không vai trò hiệu lực nào cấp quyền này.")}


async def roles(s: Session) -> dict:
    s.require("access.read")
    return {
        "roles": await s.all(
            """SELECT r.code, r.name, r.description,
                 (SELECT array_agg(g.permission||':'||g.scope ORDER BY g.permission, g.scope) FROM hr.role_grants g WHERE g.role_code=r.code) AS grants
               FROM hr.roles r ORDER BY code"""),
        "permissions": await s.all("SELECT code, description, employee_scoped FROM hr.permissions ORDER BY code"),
        "scopes": {"SELF": "chính mình", "REPORTS": "người dưới quyền trực tiếp và gián tiếp",
                   "UNIT": "đơn vị được phân công và các đơn vị con", "COMPANY": "toàn công ty"}}


async def set_status(s: Session, username: str, status: str) -> dict:
    """Khoá/mở có hiệu lực ngay ở lần gọi tiếp theo."""
    s.require("access.manage")
    u = await _user(s, username)
    if u["id"] == s.user_id:
        raise Denied("Không được tự đổi trạng thái tài khoản của mình.")
    changes.must(await s.run("UPDATE hr.users SET status=%s WHERE id=%s", status, u["id"]))
    return {"username": u["username"], "status": status}


# ----- Quản trị hệ thống: có hiệu lực ngay, không qua duyệt. Database giữ cùng giới hạn (017_system_admin.sql) -----
SYSTEM_ROLES = ("ACCESS_ADMIN", "ACCESS_APPROVER", "AUDITOR", "ETL_SERVICE", "OPERATOR")


async def system_create_user(s: Session, username: str, external_id: str, display_name: str, role_codes: list[str]) -> dict:
    s.require("access.system")
    username, external_id = username.strip().lower(), _external_id(external_id)
    if not username or not external_id:
        raise DomainError("Cần có tên tài khoản và mã định danh.")
    if await s.one("SELECT 1 FROM hr.users WHERE username=%s OR external_id=%s", username, external_id):
        raise DomainError("Tên tài khoản hoặc mã định danh đã được dùng.")
    await s.run("INSERT INTO hr.users(username, external_id, display_name, created_by) VALUES (%s,%s,%s,%s)",
                username, external_id, display_name, s.user_id)
    for code in dict.fromkeys(role_codes):
        await system_assign_role(s, username, code)
    out = {"username": username, "status": "active", "roles": sorted(set(role_codes))}
    if external_id.startswith("local:"):
        out["next_step"] = f"Chưa có mật khẩu. IT chạy trên máy chủ: hrm set-password {external_id.removeprefix('local:')}"
    return out


async def system_assign_role(s: Session, username: str, role_code: str) -> dict:
    s.require("access.system")
    u = await _user(s, username)
    if u["id"] == s.user_id:
        raise Denied("Không được tự gán vai trò cho mình.")
    if role_code not in SYSTEM_ROLES:
        raise Denied(f"Chỉ gán thẳng được: {', '.join(SYSTEM_ROLES)}. Vai trò khác cần đề nghị và duyệt.")
    if not u["created_by"]:
        raise Denied("Chỉ gán thẳng được cho tài khoản do quản trị hệ thống tạo. Tài khoản khác cần đề nghị và duyệt.")
    if await s.one("SELECT 1 FROM hr.user_roles WHERE user_id=%s AND role_code=%s AND org_unit_id IS NULL", u["id"], role_code):
        raise DomainError(f"{u['username']} đã có vai trò {role_code}.")
    await s.run("INSERT INTO hr.user_roles(user_id, role_code) VALUES (%s,%s)", u["id"], role_code)
    return {"username": u["username"], "role": role_code, "status": "Đã có hiệu lực."}


# ----- Đề nghị -----
async def propose_user(s: Session, username: str, external_id: str, display_name: str, employee_code: str | None, reason: str) -> dict:
    s.require("access.manage")
    emp = None
    if employee_code:
        emp = await s.one("SELECT * FROM hr.access_find_employee(%s)", employee_code.strip().upper())
        if not emp:
            raise DomainError(f"Không có nhân viên {employee_code}.")
    username, external_id = username.strip().lower(), _external_id(external_id)
    return await changes.propose(
        s, "user_create", f"Tạo tài khoản {username}" + (f" gắn với {emp['label']}" if emp else " (không gắn nhân viên)"),
        {"username": username, "external_id": external_id, "display_name": display_name}, reason,
        emp["id"] if emp else None)


async def propose_link(s: Session, username: str, employee_code: str, reason: str) -> dict:
    s.require("access.manage")
    u = await _user(s, username)
    if u["employee_id"]:
        raise DomainError(f"Tài khoản {u['username']} đã gắn với một hồ sơ.")
    emp = await s.one("SELECT * FROM hr.access_find_employee(%s)", employee_code.strip().upper())
    if not emp:
        raise DomainError(f"Không có nhân viên {employee_code}.")
    if await s.one("SELECT 1 FROM hr.users WHERE employee_id=%s", emp["id"]):
        raise DomainError(f"{emp['label']} đã có tài khoản.")
    return await changes.propose(s, "user_link", f"Gắn tài khoản {u['username']} với {emp['label']}", {"username": u["username"]}, reason, emp["id"], u["id"])


async def propose_assign(s: Session, username: str, role_code: str, unit_code: str | None,
                         valid_from: date | None, valid_to: date | None, reason: str) -> dict:
    s.require("access.manage")
    u, r = await _user(s, username), await _role(s, role_code)
    unit = (await s.unit(unit_code))["code"] if unit_code else None
    if await s.one("SELECT 1 FROM hr.user_roles WHERE user_id=%s AND role_code=%s AND org_unit_id IS NOT DISTINCT FROM %s",
                   u["id"], r["code"], await _unit_id(s, unit)):
        raise DomainError(f"{u['username']} đã có vai trò {r['code']}; muốn đổi thời hạn thì thu hồi trước.")
    return await changes.propose(
        s, "role_assign", f"Gán vai trò {r['code']} cho {u['username']}" + (f" tại đơn vị {unit}" if unit else ""),
        {"role": r["code"], "unit": unit,
         "valid_from": valid_from.isoformat() if valid_from else None,
         "valid_to": valid_to.isoformat() if valid_to else None}, reason, user_id=u["id"])


async def propose_revoke(s: Session, username: str, role_code: str, reason: str) -> dict:
    s.require("access.manage")
    u, r = await _user(s, username), await _role(s, role_code)
    return await changes.propose(s, "role_revoke", f"Thu hồi vai trò {r['code']} của {u['username']}",
                                 {"role": r["code"]}, reason, user_id=u["id"])


async def propose_role(s: Session, code: str, name: str, description: str, grants: list[tuple[str, str]], reason: str) -> dict:
    s.require("access.manage")
    code = code.strip().upper()
    perms = {p["code"]: p["employee_scoped"] for p in await s.all("SELECT * FROM hr.permissions")}
    for perm, scope in grants:
        if perm not in perms:
            raise DomainError(f"Không có quyền '{perm}'. Xem role_list.")
        if not perms[perm] and scope != "COMPANY":
            raise DomainError(f"Quyền '{perm}' không gắn nhân viên nên chỉ dùng phạm vi COMPANY.")
    new = {f"{p}:{sc}" for p, sc in grants}
    old = {f"{g['permission']}:{g['scope']}" for g in await s.all("SELECT * FROM hr.role_grants WHERE role_code=%s", code)}
    return await changes.propose(
        s, "role_save", f"{'Sửa' if old else 'Tạo'} vai trò {code}: thêm {sorted(new - old)}, bỏ {sorted(old - new)}",
        {"code": code, "name": name, "description": description, "grants": sorted(new)}, reason)


# ----- Áp dụng -----
@changes.applier("user_create")
async def _apply_user(s: Session, req: dict) -> None:
    p, uid = req["payload"], uuid4()
    await s.run("INSERT INTO hr.users(id, username, external_id, display_name, employee_id) VALUES (%s,%s,%s,%s,%s)",
                uid, p["username"], p["external_id"], p["display_name"], req["target_employee_id"])
    if req["target_employee_id"]:
        await s.run("INSERT INTO hr.user_roles(user_id, role_code) VALUES (%s,'EMPLOYEE')", uid)


@changes.applier("user_link")
async def _apply_link(s: Session, req: dict) -> None:
    await s.run("SELECT hr.user_link_apply(%s)", req["id"])


@changes.applier("role_assign")
async def _apply_assign(s: Session, req: dict) -> None:
    p = req["payload"]
    await s.run("""INSERT INTO hr.user_roles(user_id, role_code, org_unit_id, valid_from, valid_to)
                   VALUES (%s,%s,%s,coalesce(%s::date,current_date),%s)""",
                req["target_user_id"], p["role"], await _unit_id(s, p["unit"]), p["valid_from"], p["valid_to"])


@changes.applier("role_revoke")
async def _apply_revoke(s: Session, req: dict) -> None:
    changes.must(await s.run("DELETE FROM hr.user_roles WHERE user_id=%s AND role_code=%s",
                             req["target_user_id"], req["payload"]["role"]))


@changes.applier("role_save")
async def _apply_role(s: Session, req: dict) -> None:
    p = req["payload"]
    await s.run("""INSERT INTO hr.roles VALUES (%s,%s,%s)
                   ON CONFLICT (code) DO UPDATE SET name=excluded.name, description=excluded.description""",
                p["code"], p["name"], p["description"])
    # Thêm trước, bỏ sau: người duyệt có thể đang nhận access.approve từ chính vai trò này
    for g in p["grants"]:
        await s.run("INSERT INTO hr.role_grants VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", p["code"], *g.split(":"))
    await s.run("DELETE FROM hr.role_grants WHERE role_code=%s AND NOT (permission||':'||scope = ANY(%s))", p["code"], p["grants"])


# ----- Nhật ký -----
async def audit_search(s: Session, username: str | None, tool: str | None, outcome: str | None,
                       since: datetime | None, until: datetime | None, limit: int) -> list[dict]:
    s.require("audit.read")
    uid = (await _user(s, username))["id"] if username else None
    return await s.all(
        """SELECT id, at, hr.user_label(user_id) AS user, external_id, client_id, tool, args, outcome, detail FROM hr.audit_log
           WHERE (%s::uuid IS NULL OR user_id=%s) AND (%s::text IS NULL OR tool=%s) AND (%s::text IS NULL OR outcome=%s)
             AND (%s::timestamptz IS NULL OR at >= %s) AND (%s::timestamptz IS NULL OR at < %s)
           ORDER BY id DESC LIMIT %s""", uid, uid, tool, tool, outcome, outcome, since, since, until, until, limit)
