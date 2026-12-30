"""Cơ cấu tổ chức."""

from . import changes
from .context import Denied, DomainError, Session


async def list_units(s: Session) -> list[dict]:
    return await s.all(
        """SELECT u.code, u.name, p.code AS parent_code FROM hr.org_units u
           LEFT JOIN hr.org_units p ON p.id = u.parent_id ORDER BY u.code""")


async def save_unit(s: Session, code: str, name: str, parent_code: str | None) -> dict:
    s.require("org.write")
    code = code.strip().upper()
    cur = await s.one("SELECT * FROM hr.org_units WHERE code = %s", code)
    if cur:
        if parent_code is not None:
            raise DomainError("Đơn vị đã tồn tại. Để đổi đơn vị cha hãy dùng org_unit_move_propose.")
        if not await s.run("UPDATE hr.org_units SET name = %s WHERE id = %s", name, cur["id"]):
            raise Denied("Không được phép sửa đơn vị.")
        return {"code": code, "result": "renamed"}
    parent = (await s.unit(parent_code))["id"] if parent_code else None
    await s.run("INSERT INTO hr.org_units(code, name, parent_id) VALUES (%s,%s,%s)", code, name, parent)
    return {"code": code, "result": "created"}


async def propose_move(s: Session, code: str, new_parent_code: str, reason: str) -> dict:
    unit, parent = await s.unit(code), await s.unit(new_parent_code)
    await _check_cycle(s, unit["id"], parent["id"])
    return await changes.propose(s, "org_move", f"Chuyển đơn vị {unit['code']} về dưới {parent['code']}",
                                 {"unit": unit["code"], "new_parent": parent["code"]}, reason)


async def _check_cycle(s: Session, unit_id, parent_id) -> None:
    if await s.one(
        """WITH RECURSIVE t AS (SELECT %s::uuid AS id UNION
             SELECT c.id FROM hr.org_units c JOIN t ON c.parent_id = t.id)
           SELECT 1 FROM t WHERE id = %s""", unit_id, parent_id):
        raise DomainError("Đơn vị cha mới nằm bên trong chính đơn vị này.")


@changes.applier("org_move")
async def _apply_move(s: Session, req: dict) -> None:
    unit, parent = await s.unit(req["payload"]["unit"]), await s.unit(req["payload"]["new_parent"])
    await _check_cycle(s, unit["id"], parent["id"])
    changes.must(await s.run("UPDATE hr.org_units SET parent_id = %s WHERE id = %s", parent["id"], unit["id"]))
