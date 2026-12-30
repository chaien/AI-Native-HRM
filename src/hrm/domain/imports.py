"""Nhập hàng loạt hồ sơ và lương: nháp -> kiểm từng dòng -> trình cả danh sách -> duyệt -> ghi tất cả hoặc không ghi gì."""

import csv
import io
import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal

from psycopg.types.json import Jsonb

from . import changes, moves
from .context import NOT_FOUND, Denied, DomainError, Session

MAX_ROWS = 500

# tên cột -> nhãn trong file mẫu
EMPLOYEE = {
    "code": "Mã nhân viên", "full_name": "Họ và tên", "job_title": "Chức danh", "unit_code": "Mã đơn vị", "hire_date": "Ngày vào làm",
    "manager_code": "Mã quản lý trực tiếp", "work_email": "Email công việc", "date_of_birth": "Ngày sinh", "gender": "Giới tính", "phone": "Điện thoại",
    "personal_email": "Email cá nhân", "address": "Địa chỉ", "national_id": "Số CCCD", "tax_code": "Mã số thuế", "social_insurance_no": "Số BHXH",
    "bank_name": "Ngân hàng", "bank_account": "Số tài khoản", "contract_no": "Số hợp đồng", "contract_type": "Loại hợp đồng",
    "contract_start": "Hợp đồng từ ngày", "contract_end": "Hợp đồng đến ngày"}
SALARY = {
    "code": "Mã nhân viên", "base_salary": "Lương cơ bản", "grade": "Ngạch", "step": "Bậc", "allowance": "Tổng phụ cấp",
    "position_allowance": "Trong đó phụ cấp chức vụ", "effective_from": "Hiệu lực từ ngày"}
KINDS = {"employees": ("employee_import", EMPLOYEE), "salaries": ("salary_import", SALARY)}
REQUIRED = {"employees": ("full_name", "job_title", "unit_code", "hire_date"), "salaries": ("effective_from", "allowance")}
DATES = {"hire_date", "date_of_birth", "contract_start", "contract_end", "effective_from"}
CONTRACTS = {"thử việc": "probation", "xác định thời hạn": "fixed_term", "không xác định thời hạn": "indefinite"}
LOST_ZERO = "có thể Excel đã bỏ số 0 ở đầu hoặc làm tròn; hãy kiểm tra lại với giấy tờ gốc"
FORMATS = {
    "national_id": (r"\d{12}|\d{9}", f"CCCD phải có 12 số (CMND cũ: 9 số); {LOST_ZERO}"),
    "tax_code": (r"\d{10}|\d{12}|\d{10}-?\d{3}", f"mã số thuế phải có 10, 12 hoặc 13 số; {LOST_ZERO}"),
    "social_insurance_no": (r"\d{10}|\d{12}", f"số BHXH phải có 10 số (hoặc 12 số nếu dùng số định danh); {LOST_ZERO}"),
    "phone": (r"(0|\+)\d{8,14}", f"điện thoại phải bắt đầu bằng 0 hoặc +; {LOST_ZERO}"),
    "bank_account": (r"[A-Z0-9]{4,30}", "số tài khoản chỉ gồm chữ và số, viết liền"),
    "work_email": (r"[^@\s]+@[^@\s]+\.[^@\s]+", "email công việc không đúng dạng"),
    "personal_email": (r"[^@\s]+@[^@\s]+\.[^@\s]+", "email cá nhân không đúng dạng")}


def _spec(s: Session, kind: str) -> tuple[str, dict]:
    db_kind, cols = KINDS[kind]
    s.require("employee.import.propose" if kind == "employees" else "compensation.import.propose")
    return db_kind, cols


def parse(data: str, cols: dict[str, str]) -> dict[str, dict]:
    """CSV -> {mã: {cột: chuỗi}}. Chỉ kiểm cấu trúc; nội dung từng ô kiểm ở bước sau."""
    text = data.lstrip("\ufeff").strip()
    first = text.partition("\n")[0]
    reader = csv.reader(io.StringIO(text), delimiter=max(",;\t", key=first.count), strict=True)
    names = {c: c for c in cols} | {label.casefold(): c for c, label in cols.items()}
    try:
        lines = [[c.strip() for c in r] for r in reader]
    except csv.Error:
        raise DomainError("Không đọc được CSV: kiểm tra dấu ngoặc kép; ô có dấu phẩy phải đặt trong ngoặc kép.") from None
    head = [h.strip("* ").casefold() for h in lines[0]] if lines else []
    unknown = [lines[0][i] for i, h in enumerate(head) if h not in names]
    if unknown:
        raise DomainError(f"Cột không dùng được: {', '.join(unknown)[:300]}. Bỏ các cột này, hoặc đổi sang tên đúng: {', '.join(cols)}.")
    fields = [names[h] for h in head]
    if "code" not in fields or len(set(fields)) != len(fields):
        raise DomainError("Dòng đầu phải là tên cột, mỗi cột một lần, và có cột code.")
    out: dict[str, dict] = {}
    for n, r in enumerate(lines[1:], 2):
        if not any(r):
            continue
        if len(r) != len(fields):
            raise DomainError(f"Dòng {n} có {len(r)} ô, trong khi có {len(fields)} cột. Ô có dấu phẩy phải đặt trong ngoặc kép.")
        row = {f: " ".join(v.split()) for f, v in zip(fields, r, strict=True)}
        code = row["code"] = row["code"].upper()
        if code == "VIDU" or row.get("full_name", "").endswith("Ví Dụ"):
            raise DomainError(f"Dòng {n} là dòng ví dụ của file mẫu; bỏ dòng này rồi gửi lại.")
        if not code:
            raise DomainError(f"Dòng {n} thiếu mã nhân viên. Công ty chưa có mã thì thống nhất cách đặt, ví dụ NV00001, NV00002.")
        if code in out:
            raise DomainError(f"Mã {code} xuất hiện hai lần (dòng {n}).")
        out[code] = row
    return out


def _lost_zero(r: dict) -> bool:
    """CCCD còn 10-11 số (mã tỉnh luôn bắt đầu bằng 0), hoặc điện thoại còn 9 số: đã bị đọc như số chứ không phải chữ."""
    return bool(re.fullmatch(r"[1-9]\d{9,10}", r.get("national_id") or "") or re.fullmatch(r"[1-9]\d{8}", r.get("phone") or ""))


def _reject_broken_read(rows: dict[str, dict]) -> None:
    """Nhiều dòng mất số 0 nghĩa là cả lần đọc file bị hỏng. Số tài khoản cũng hỏng theo mà không nhận ra được, nên không cho vá từng cột."""
    known = [r for r in rows.values() if r.get("national_id") or r.get("phone")]
    bad = [r["code"] for r in known if _lost_zero(r)]
    if len(bad) >= 2 and len(bad) * 2 >= len(known):
        raise DomainError(f"{len(bad)} người bị mất số 0 ở đầu CCCD hoặc điện thoại ({', '.join(bad[:5])}...): file đang bị đọc như số. Số tài khoản, mã số thuế, "
                          "số BHXH nhiều khả năng cũng sai. KHÔNG sửa từng cột, không tự thêm số 0. Đọc lại file ở dạng văn bản (openpyxl, hoặc pandas với dtype=str) "
                          "rồi gửi lại tất cả. Nếu chính file gốc đã mất số 0 thì người lập phải sửa file theo giấy tờ gốc.")


def _date(v: str) -> date:
    v = re.sub(r"[ T]00:00(:00)?(\.0+)?$", "", v)
    return date.fromisoformat(v) if re.fullmatch(r"\d{4}-\d\d-\d\d", v) else datetime.strptime(v, "%d/%m/%Y").date()


def _clean(raw: dict, kind: str, cols: dict, errs: list[str]) -> dict:
    row: dict = {k: v for k, v in raw.items() if v}
    for f in REQUIRED[kind]:
        if f not in row:
            errs.append(f"thiếu {f} ({cols[f]})" + ("; không có phụ cấp thì ghi 0" if f == "allowance" else ""))
    for f in DATES & row.keys():
        try:
            row[f] = _date(row[f])
            if not 1930 <= row[f].year <= 2100:
                raise ValueError
        except ValueError:
            errs.append(f"{f} không phải ngày hợp lệ (dạng 2024-01-31 hoặc 31/01/2024)")
            del row[f]
    for f in ("base_salary", "allowance", "position_allowance", "step"):
        if f in row:
            if re.fullmatch(r"\d{1,12}", row[f]):
                row[f] = int(row[f])
            else:
                errs.append(f"{f} chỉ ghi chữ số, không có dấu chấm hay phẩy (ví dụ 15000000)")
                del row[f]
    for f, (pattern, msg) in FORMATS.items():
        if f in row:
            if f not in ("work_email", "personal_email"):
                row[f] = re.sub(r"[ .]", "", row[f]).upper()
            if not re.fullmatch(pattern, row[f]):
                errs.append(msg)
    return row


async def _check_employees(s: Session, raws: dict[str, dict]) -> tuple[list[dict], dict, dict, dict]:
    units = {u["code"]: u["ok"] for u in await s.all(
        "SELECT code, id IN (SELECT hr.visible_units('employee.create')) AS ok FROM hr.org_units")}
    errors: dict[str, list[str]] = {}
    warnings: dict[str, list[str]] = {}
    rows = []
    for code, raw in raws.items():
        errs, warns = errors.setdefault(code, []), warnings.setdefault(code, [])
        r = _clean(raw, "employees", EMPLOYEE, errs)
        rows.append(r)
        if not re.fullmatch(r"[A-Z0-9._-]{1,20}", code):
            errs.append("mã nhân viên chỉ gồm chữ không dấu, số, dấu chấm, gạch; tối đa 20 ký tự")
        for f in ("unit_code", "manager_code"):
            if f in r:
                r[f] = r[f].upper()
        if "work_email" in r:
            r["work_email"] = r["work_email"].lower()
        if (u := r.get("unit_code")) and not units.get(u):
            errs.append(f"không có đơn vị {u}; tạo bằng org_unit_save" if u not in units else f"bạn không được tạo nhân viên trong đơn vị {u}")
        if _lost_zero(raw) and "bank_account" in r:
            warns.append("số tài khoản có thể cũng mất số 0 ở đầu; kiểm tra lại với file gốc")
        if len(t := r.get("tax_code", "")) == 10 and r.get("national_id", "") == "00" + t:
            errs.append("mã số thuế giống CCCD nhưng mất hai số 0 ở đầu")
        hired, born = r.get("hire_date"), r.get("date_of_birth")
        if hired and born and (hired.year - born.year - ((hired.month, hired.day) < (born.month, born.day))) < 15:
            errs.append("chưa đủ 15 tuổi khi vào làm; kiểm tra ngày sinh, ngày vào làm")
        if ("bank_account" in r) != ("bank_name" in r):
            errs.append("bank_name và bank_account phải đi cùng nhau")
        contract = [f for f in ("contract_no", "contract_type", "contract_start", "contract_end") if f in r]
        if contract:
            t = r["contract_type"] = CONTRACTS.get(r.get("contract_type", "").casefold(), r.get("contract_type"))
            a, b = r.get("contract_start"), r.get("contract_end")
            if not r.get("contract_no") or not a or t not in CONTRACTS.values():
                errs.append("hợp đồng cần đủ contract_no, contract_type (probation, fixed_term, indefinite), contract_start")
            elif (t == "indefinite") != (b is None) or (b and b < a):
                errs.append("hợp đồng không xác định thời hạn thì để trống contract_end; loại khác cần contract_end sau contract_start")
            elif t == "probation" and not (await s.one("SELECT %s::date < (%s::date + interval '2 months')::date AS ok", b, a))["ok"]:
                errs.append("hợp đồng thử việc tối đa 2 tháng")
            elif b and b < s.today:
                warns.append("hợp đồng đã hết hạn")
        else:
            warns.append("chưa có hợp đồng")
        for f, text in (("manager_code", "chưa có quản lý trực tiếp"), ("national_id", "chưa có CCCD"), ("bank_account", "chưa có tài khoản nhận lương")):
            if f not in r:
                warns.append(text)

    # Trùng trong danh sách và với dữ liệu đã có
    for f in ("work_email", "national_id", "contract_no"):
        n = Counter(r[f] for r in rows if f in r)
        for r in rows:
            if n[r.get(f)] > 1:
                errors[r["code"]].append(f"{f} trùng với dòng khác trong danh sách")
    taken = {(t["field"], t["value"]) for t in await s.all("SELECT * FROM hr.import_taken(%s,%s,%s)", *(
        [r[f] for r in rows if f in r] for f in ("work_email", "national_id", "contract_no")))}
    managers = {r["manager_code"] for r in rows if "manager_code" in r}
    known = {k["code"]: k["working"] for k in await s.all("SELECT * FROM hr.import_codes(%s)", list(managers | raws.keys()))}
    boss = {r["code"]: r.get("manager_code") for r in rows}
    for r in rows:
        code, m = r["code"], r.get("manager_code")
        if code in known:
            errors[code].append("mã nhân viên đã có trong hệ thống")
        errors[code] += [f"{f} đã có trong hệ thống" for f in ("work_email", "national_id", "contract_no") if (f, r.get(f)) in taken]
        if m and m not in raws and not known.get(m):
            errors[code].append(f"quản lý {m} không có trong danh sách và hệ thống" if m not in known else f"quản lý {m} đã nghỉ việc")
        seen, up = set(), m
        while up in boss and up != code and up not in seen:
            seen.add(up)
            up = boss[up]
        if up == code:
            errors[code].append("tuyến quản lý bị vòng lặp")
    same = Counter((r.get("full_name", "").casefold(), r.get("date_of_birth")) for r in rows)
    for r in rows:
        if same[(r.get("full_name", "").casefold(), r.get("date_of_birth"))] > 1:
            warnings[r["code"]].append("trùng họ tên và ngày sinh với dòng khác")
    return rows, errors, warnings, {"by_unit": dict(Counter(r.get("unit_code", "?") for r in rows))}


async def _check_salaries(s: Session, raws: dict[str, dict]) -> tuple[list[dict], dict, dict, dict]:
    emps = {e["code"]: e for e in await s.all(
        """SELECT e.code, e.full_name, e.hire_date, e.termination_date, c.effective_from, c.base_salary, c.allowance, c.position_allowance
           FROM hr.employees e LEFT JOIN LATERAL (SELECT * FROM hr.compensation x WHERE x.employee_id=e.id ORDER BY x.effective_from DESC LIMIT 1) c ON true
           WHERE e.code = ANY(%s) AND e.id IN (SELECT hr.visible_employees('compensation.propose'))""", list(raws))}
    deciders = {r["code"] for r in await s.all("SELECT import_pay_deciders AS code FROM hr.import_pay_deciders(%s)", list(raws))}
    locked = (await s.one("SELECT max(to_date) AS d FROM hr.payroll_periods WHERE status <> 'draft'"))["d"]
    policy = await s.one("SELECT regional_minimum_wage AS w FROM hr.payroll_policies WHERE effective_from <= %s ORDER BY effective_from DESC LIMIT 1", s.today)
    scale: dict[tuple, tuple | str] = {}
    errors: dict[str, list[str]] = {}
    warnings: dict[str, list[str]] = {}
    rows, before = [], Decimal(0)
    for code, raw in raws.items():
        errs, warns = errors.setdefault(code, []), warnings.setdefault(code, [])
        r = _clean(raw, "salaries", SALARY, errs)
        rows.append(r)
        e = emps.get(code)
        if not e:
            errs.append("không có nhân viên này; nhập và duyệt hồ sơ trước")
            continue
        r["full_name"] = e["full_name"]
        start = r.get("effective_from")
        if e["termination_date"] and e["termination_date"] < s.today:
            errs.append("đã nghỉ việc")
        if code in deciders:
            errs.append("người này review hoặc duyệt lương nên lương của họ phải trình riêng bằng compensation_change_propose")
        if start and start < e["hire_date"]:
            errs.append(f"hiệu lực trước ngày vào làm ({e['hire_date']:%d/%m/%Y})")
        if start and e["effective_from"] and start <= e["effective_from"]:
            errs.append(f"đã có mức lương từ {e['effective_from']:%d/%m/%Y}; ngày hiệu lực mới phải sau ngày đó")
        if start and locked and start <= locked:
            errs.append(f"kỳ lương tới {locked:%d/%m/%Y} đã khoá; ngày hiệu lực phải sau ngày đó")
        g, st = r.get("grade"), r.get("step")
        if (g is None) != (st is None) or (g is None) == ("base_salary" not in r):
            errs.append("nêu base_salary, HOẶC cả grade và step để lấy lương theo thang")
        elif g and start:
            if st < 1:
                errs.append("step phải từ 1")
                continue
            key = (g, st, start)
            if key not in scale:
                try:
                    scale[key] = await moves.grade_salary(s, g, st, start)
                except DomainError as x:
                    scale[key] = str(x)
            if isinstance(scale[key], str):
                errs.append(scale[key])
                continue
            r["grade"], r["base_salary"] = scale[key]
        if "position_allowance" not in r:
            r["position_allowance"] = e["position_allowance"] or 0
        if r["position_allowance"] > r.get("allowance", 0):
            errs.append("allowance là TỔNG phụ cấp, phải gồm cả phụ cấp chức vụ")
        base = r.get("base_salary")
        if base == 0:
            errs.append("lương cơ bản bằng 0")
        elif base and policy and base < policy["w"]:
            warns.append("lương cơ bản thấp hơn lương tối thiểu vùng đang cấu hình")
        if base and e["base_salary"] is not None:
            before += e["base_salary"] + e["allowance"]
            r["current_base_salary"], r["current_allowance"] = e["base_salary"], e["allowance"]
            if base > e["base_salary"] * 2 or base < e["base_salary"] / 2:
                warns.append("lương thay đổi trên hai lần so với hiện tại")
    new = [r for r in rows if "current_base_salary" not in r]
    return rows, errors, warnings, {
        "total_base_salary": sum(Decimal(r.get("base_salary", 0)) for r in rows), "total_allowance": sum(Decimal(r.get("allowance", 0)) for r in rows),
        "first_salary": len(new), "salary_changes": len(rows) - len(new), "current_total_of_changed": before}


async def _check(s: Session, kind: str, raws: dict[str, dict]):
    return await (_check_employees if kind == "employees" else _check_salaries)(s, raws)


async def _load(s: Session, db_kind: str) -> dict[str, dict]:
    d = await s.one("SELECT rows FROM hr.import_drafts WHERE user_id=%s AND kind=%s", s.user_id, db_kind)
    return {r["code"]: r for r in d["rows"]} if d else {}


async def _pending(s: Session, db_kind: str) -> None:
    if p := await s.one("SELECT id FROM hr.change_requests WHERE kind=%s AND status='pending' AND requested_by=%s LIMIT 1", db_kind, s.user_id):
        raise DomainError(f"Danh sách trước của bạn đang chờ duyệt (yêu cầu {p['id']}). Muốn sửa thì rút lại bằng change_request_cancel; bản nháp vẫn còn.")


def _group(notes: dict[str, list[str]]) -> list[dict]:
    """Gom theo nội dung: danh sách dài thường lặp lại cùng một thiếu sót."""
    by: dict[str, list[str]] = {}
    for code, texts in notes.items():
        for t in texts:
            by.setdefault(t, []).append(code)
    return [{"note": t, "count": len(c), "codes": c[:20]} for t, c in sorted(by.items(), key=lambda x: -len(x[1]))]


async def draft(s: Session, kind: str, mode: str, data: str | None, remove_codes: list[str]) -> dict:
    db_kind, cols = _spec(s, kind)
    if mode == "discard":
        await s.run("DELETE FROM hr.import_drafts WHERE user_id=%s AND kind=%s", s.user_id, db_kind)
        return {"kind": kind, "result": "discarded"}
    await _pending(s, db_kind)
    new = parse(data, cols) if data else {}
    _reject_broken_read(new)
    raws = await _load(s, db_kind) if mode == "update" else {}
    for c in remove_codes:
        raws.pop(c.strip().upper(), None)
    for code, r in new.items():
        # Sửa nhiều người một lần thì ô không cần sửa thường để trống: trống = giữ nguyên, "-" = xoá
        raws[code] = raws.get(code, {}) | {k: "" if v == "-" else v for k, v in r.items() if v}
    if not raws:
        raise DomainError("Danh sách trống.")
    if len(raws) > MAX_ROWS:
        raise DomainError(f"Tối đa {MAX_ROWS} người mỗi danh sách; hãy trình thành nhiều đợt.")
    rows, errors, warnings, totals = await _check(s, kind, raws)
    await s.run("""INSERT INTO hr.import_drafts(user_id, kind, rows) VALUES (%s,%s,%s)
                   ON CONFLICT (user_id, kind) DO UPDATE SET rows=excluded.rows, updated_at=now()""", s.user_id, db_kind, Jsonb(list(raws.values())))
    bad = {c: e for c, e in errors.items() if e}
    return {"kind": kind, "received_now": len(new), "total_rows": len(rows), "rows_with_errors": len(bad),
            "errors": [{"code": c, "problems": e} for c, e in list(bad.items())[:50]], "warnings": _group(warnings), "totals": totals,
            "next_step": "CHƯA lưu vào hồ sơ. " + ("Sửa các dòng lỗi: gửi lại bằng mode=update, chỉ cần cột code và các cột cần sửa; ô trống = giữ nguyên, dấu - = xoá." if bad else
                         "Đối chiếu total_rows và totals với file gốc cùng người dùng, rồi trình bằng import_submit.")}


async def submit(s: Session, kind: str, expected_rows: int, reason: str) -> dict:
    db_kind, _ = _spec(s, kind)
    await _pending(s, db_kind)
    raws = await _load(s, db_kind)
    if not raws:
        raise DomainError("Chưa có bản nháp; dùng import_draft trước.")
    if len(raws) != expected_rows:
        raise DomainError(f"Bản nháp có {len(raws)} người, không phải {expected_rows}. Kiểm tra xem còn thiếu hay thừa dòng nào so với file gốc.")
    rows, errors, warnings, totals = await _check(s, kind, raws)
    if bad := [c for c, e in errors.items() if e]:
        raise DomainError(f"Còn {len(bad)} dòng lỗi: {', '.join(bad[:20])}. Xem lại bằng import_draft (mode=update).")
    what = "hồ sơ" if kind == "employees" else "mức lương"
    payload = {"rows": [{k: v.isoformat() if isinstance(v, date) else int(v) if isinstance(v, Decimal) and v == int(v) else str(v) if isinstance(v, Decimal) else v
                         for k, v in r.items()} for r in rows],
               "totals": {k: int(v) if isinstance(v, Decimal) else v for k, v in totals.items()}, "warnings": _group(warnings)}
    return await changes.propose(s, db_kind, f"Nhập {len(rows)} {what}", payload, reason) | {"totals": totals}


async def view(s: Session, request_id: int | None, kind: str, code: str | None, limit: int, offset: int) -> dict:
    """Từng dòng của một yêu cầu (người trình, người review, người duyệt) hoặc của bản nháp của chính mình."""
    db_kind = KINDS[kind][0]
    if request_id is None:
        rows = list((await _load(s, db_kind)).values())
    else:
        req = await s.one("SELECT payload FROM hr.change_requests WHERE id=%s AND kind=%s", request_id, db_kind)
        if not req:
            raise Denied(NOT_FOUND)
        if on := req["payload"].get("redacted_on"):
            raise DomainError(f"Danh sách này đã được xoá ngày {on} theo thời hạn lưu dữ liệu cá nhân.")
        rows = req["payload"]["rows"]
    if code:
        rows = [r for r in rows if r["code"] == code.strip().upper()]
    return {"total": len(rows), "rows": rows[offset:offset + limit]}


@changes.applier("employee_import")
async def _apply_employees(s: Session, req: dict) -> dict:
    n = (await s.one("SELECT hr.import_apply_employees(%s) AS n", req["id"]))["n"]
    return {"created": n, "next_steps": ["Quản trị quyền tạo tài khoản đăng nhập (access_user_create_propose), hoặc gắn tài khoản đã có (access_user_link_propose).",
                                         "Chuyên viên lương nhập lương: import_draft với kind=salaries.",
                                         "Người đang thử việc: bắt đầu theo dõi bằng probation_start."]}


@changes.applier("salary_import")
async def _apply_salaries(s: Session, req: dict) -> dict:
    return {"applied": (await s.one("SELECT hr.import_apply_salaries(%s) AS n", req["id"]))["n"]}
