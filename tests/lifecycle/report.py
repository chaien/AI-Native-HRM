"""Ghi kịch bản kèm kết quả của chính lần chạy ra một trang HTML."""

from collections import Counter
from datetime import datetime
from html import escape as e
from pathlib import Path

from scenario import PEOPLE, ROLE_CODES, Scenario, dong

# Chức năng không thuộc vòng đời của một người, kèm nơi đã kiểm riêng
OUTSIDE = {
    "Nhập nhiều nhân viên từ Excel": (["import_draft", "import_submit", "import_rows"], "test_imports.py"),
    "Công ty chủ động cho nghỉ": (["employee_termination_propose"], "test_offboarding.py"),
    "Huỷ kỳ thử việc mở nhầm": (["probation_cancel"], "test_probation.py"),
    "Sửa mẫu tiếp nhận": (["onboarding_template_save"], "test_onboarding.py"),
    "Đổi đơn vị cha": (["org_unit_move_propose"], "test_hrm.py"),
    "Đổi tham số bảo hiểm, thuế theo luật": (["payroll_policy_propose"], "test_payroll.py"),
    "Cập nhật danh sách đánh giá khi có người mới, người nghỉ": (["appraisal_roster_sync"], "test_appraisal.py"),
    "Tạo, sửa, thu hồi vai trò": (["role_save_propose", "role_revoke_propose"], "test_hrm.py"),
    "Quản trị hệ thống dựng tài khoản ban đầu": (["system_user_create", "system_role_assign"], "test_system_admin.py"),
    "Gắn tài khoản đã có vào hồ sơ": (["access_user_link_propose"], "test_imports.py"),
}
NOTES = {"2027-03": "Thử việc, trừ nửa công ngày 10/3", "2027-04": "Thử việc đủ tháng", "2027-05": "Chính thức từ 1/5, bắt đầu đóng bảo hiểm", "2027-06": "Có người phụ thuộc; nghỉ phép 3 ngày hưởng lương",
         "2027-08": "Nâng bậc 2 từ 1/8", "2027-09": "Sang phòng KD2", "2027-10": "Trưởng nhóm, thêm phụ cấp chức vụ", "2028-04": "Nghỉ phép 2 ngày hưởng lương", "2028-05": "Hết giảm trừ người phụ thuộc", "2028-06": "Kỳ cuối trong bảng lương tháng"}

CSS = """
:root{color-scheme:light dark;--bg:light-dark(#fff,#0d0e18);--alt:light-dark(#eef0f3,#161826);--ink:light-dark(#14110f,#eceef6);--ink2:light-dark(#50535c,#a9adbd);--line:light-dark(#d4d7de,#30344a);--blue:light-dark(#1d2bd8,#a3acff);--bar:light-dark(#1d2bd8,#6f7cff);--no:light-dark(#8a4b00,#f0b35e);--ok:light-dark(#14683a,#7fd3a0)}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}html{scroll-padding-top:64px;scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 Inter,"Segoe UI",system-ui,sans-serif;overflow-x:clip}
.band{padding:clamp(32px,4.5vw,60px) max(5vw,16px)}.alt{background:var(--alt)}.in{max-width:1120px;margin:auto}
h1,h2{font-family:Spectral,Georgia,serif;font-weight:500;line-height:1.14;text-wrap:balance;margin:0}h1{font-size:clamp(32px,4.6vw,48px);max-width:19em}h2{font-size:clamp(25px,3vw,34px)}
h3{font-size:17px;font-weight:600;margin:28px 0 8px}p{margin:0}ul{padding-left:20px;margin:0}li{margin:6px 0}
.lead{font-size:17px;color:var(--ink2);max-width:68ch;margin:12px 0 22px}
.facts{display:flex;flex-wrap:wrap;gap:12px 48px;margin:26px 0 0}.facts div{display:flex;flex-direction:column-reverse}.facts dt{color:var(--ink2);font-size:15px}.facts dd{margin:0;font:500 34px/1.15 Spectral,Georgia,serif}
nav{position:sticky;top:0;z-index:2;background:var(--bg);border-bottom:1px solid var(--line)}nav div{max-width:1120px;margin:auto;display:flex;overflow-x:auto}
nav a{flex:none;padding:13px 12px;color:var(--ink);text-decoration:none;font-size:15px}nav a:hover{color:var(--blue);text-decoration:underline}
:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
.pay{display:grid;gap:2px;margin:0}.pay div{display:grid;grid-template-columns:76px minmax(0,1fr) 124px minmax(0,1.1fr);gap:14px;align-items:center;min-height:30px;font-size:15px}.pay i{display:block;height:16px;background:var(--bar);border-radius:0 4px 4px 0}.pay b{font-weight:600;text-align:right;font-variant-numeric:tabular-nums}.pay span:last-child{color:var(--ink2)}
.pick{display:flex;align-items:center;gap:12px;flex-wrap:wrap}select{font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);border-radius:6px;min-height:44px;padding:0 12px;max-width:100%}
ol.steps{list-style:none;padding:0;margin:0;border-top:1px solid var(--line)}
.steps li{display:grid;grid-template-columns:92px 172px minmax(0,1.15fr) minmax(0,1fr);gap:4px 22px;margin:0;padding:12px 0;border-bottom:1px solid var(--line);font-size:15px}
.steps li[hidden]{display:none}.when{color:var(--ink2);font-variant-numeric:tabular-nums}.when b{display:block;color:var(--ink);font-weight:600}.who b{display:block;font-weight:600}.who span,.want{color:var(--ink2)}
q{quotes:"“" "”";font-weight:500}.want{margin-top:4px}.got b{color:var(--ok);font-weight:600}.no .got b{color:var(--no)}code{display:block;margin-top:4px;color:var(--ink2);font:13px/1.45 ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
table{width:100%;border-collapse:collapse;font-size:15px}th{text-align:left;font-weight:600;color:var(--ink2);border-bottom:2px solid var(--ink);padding:8px 16px 8px 0}td{padding:10px 16px 10px 0;border-bottom:1px solid var(--line);vertical-align:top}td:first-child{font-weight:600}td code{margin:0}
@media(max-width:820px){.steps li{grid-template-columns:92px minmax(0,1fr)}.steps .do,.steps .got{grid-column:1/-1}.pay div{grid-template-columns:70px minmax(0,1fr) 116px;gap:0 10px;padding:4px 0}.pay span:last-child{grid-column:2/-1;font-size:14px}}
@media(max-width:600px){.stack thead{display:none}.stack tr{display:block;padding:10px 0;border-bottom:1px solid var(--line)}.stack td{display:block;border:0;padding:2px 0}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
@media print{nav,.pick{display:none}.band{padding:16px 0}.steps li,tr{break-inside:avoid}h2,h3{break-after:avoid}body{font-size:12px}.pay i{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
"""


def write(t: Scenario, path: str) -> None:
    catalog = set().union(*t.catalog.values())
    skipped = catalog - t.st.used.keys()
    listed = {x for tools, _ in OUTSIDE.values() for x in tools}
    assert skipped == listed, f"Danh sách ngoài kịch bản chưa khớp: {skipped ^ listed}"
    tests = Path(__file__).resolve().parents[1]
    for tools, f in OUTSIDE.values():
        text = (tests / f).read_text()
        assert all(f'"{x}"' in text for x in tools), f"{f} không kiểm {tools}"

    n = Counter(s.who for s in t.steps)
    refusals = sum(s.refusal for s in t.steps)
    titles = [c for c, _ in t.chapters]
    top = max(s["net"] for s in t.slips)
    pay = "".join(f'<div><span>{s["month"][5:]}/{s["month"][:4]}</span><i style="width:{s["net"] / top * 100:.1f}%"></i><b>{dong(s["net"])}</b><span>{NOTES.get(s["month"], "")}</span></div>' for s in t.slips)
    body, i = "", 0
    for k, (title, intro) in enumerate(t.chapters):
        rows = ""
        for s in (s for s in t.steps if s.chapter == title):
            i += 1
            name, role = PEOPLE[s.who]
            say = e(s.say) if s.say.startswith("(") else f"<q>{e(s.say)}</q>"
            rows += (f'<li data-who="{s.who}"{" class=no" if s.refusal else ""}><div class="when"><b>Bước {i}</b>{s.at:%d/%m/%Y}</div><div class="who"><b>{e(role)}</b><span>{e(name) if name != role else ""}</span></div>'
                     f'<div class="do"><p>{say}</p><p class="want">Mong đợi: {e(s.expect)}</p></div>'
                     f'<div class="got"><p><b>{"Đạt, bị chặn đúng" if s.refusal else "Đạt"}</b> {e(s.actual.removeprefix("Bị từ chối: "))}</p><code>{e(", ".join(s.tools))}</code></div></li>')
        body += f'<section id="c{k + 1}" class="band{" alt" if k % 2 else ""}"><div class="in"><h2>{k + 1}. {e(title)}</h2><p class="lead">{e(intro)}</p><ol class="steps">{rows}</ol></div></section>'
    roles = "".join(f"<tr><td>{e(PEOPLE[u][1])}</td><td>{e(PEOPLE[u][0])}</td><td><code>{', '.join(ROLE_CODES[u])}</code></td><td>{n[u]} bước</td></tr>" for u in PEOPLE)
    outside = "".join(f"<tr><td>{e(k)}</td><td><code>{', '.join(v[0])}</code></td><td><code>tests/{v[1]}</code></td></tr>" for k, v in OUTSIDE.items())
    options = "".join(f'<option value="{u}">{e(PEOPLE[u][1])}{"" if PEOPLE[u][0] == PEOPLE[u][1] else " – " + e(PEOPLE[u][0])}</option>' for u in PEOPLE)
    short = ["Trước khi vào", "Ngày đầu", "Chấm công", "Lương đầu tiên", "Thử việc", "Chính thức", "Nâng bậc", "Điều chuyển", "Bổ nhiệm", "Nghỉ việc", "Quyết toán"]
    assert len(short) == len(titles)
    html = f"""<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>Kịch bản vòng đời nhân viên</title>
<meta name="claude:search" content="Kịch bản kiểm thử vòng đời một nhân viên trên hệ thống quản trị nhân sự: tiếp nhận, thử việc, chính thức, trả lương, đánh giá, nâng bậc, điều chuyển, bổ nhiệm, nghỉ việc, quyết toán. {len(t.steps)} bước, đủ các vai trò nghiệp vụ, kèm kết quả chạy. Test case, UAT, test script.">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=Spectral:wght@500&display=swap">
<style>{CSS}</style></head><body>
<header class="band"><div class="in"><h1>Từ ngày vào làm đến ngày nhận quyết toán: {len(t.steps)} bước, tất cả đạt</h1>
<p class="lead">Kịch bản theo Nguyễn Thị Mai qua 17 tháng, từ 22/02/2027 đến 25/07/2028. Mỗi bước ghi ai nói gì với Claude, mong đợi gì, và hệ thống trả về gì trong lần chạy {datetime.now():%d/%m/%Y}.</p>
<dl class="facts"><div><dt>vai trò tham gia</dt><dd>{len({c for u in n for c in ROLE_CODES[u]})}/12</dd></div><div><dt>chức năng đã dùng</dt><dd>{len(catalog) - len(skipped)}/{len(catalog)}</dd></div><div><dt>bước phải bị từ chối, đều bị chặn đúng lý do</dt><dd>{refusals}</dd></div></dl>
<h3>Thực nhận của Mai từng kỳ, đã đối chiếu với phép tính độc lập</h3><div class="pay">{pay}</div>
</div></header>
<nav aria-label="Các chặng"><div>{''.join(f'<a href="#c{k + 1}">{x}</a>' for k, x in enumerate(short))}<a href="#them">Vai trò và phạm vi</a></div></nav>
<main><section class="band alt" style="padding-bottom:0"><div class="in"><h2>Cách đọc và cách chạy lại</h2><div class="lead" style="margin-bottom:0"><ul>
<li>Chạy tự động: <code style="display:inline">uv run python tests/lifecycle/run.py</code>, khoảng một phút, trên hệ thống tạm với đồng hồ giả. Cần PostgreSQL và libfaketime.</li>
<li>Chạy tay: mở mỗi vai trò trong một cuộc trò chuyện riêng rồi nói theo cột giữa. Đồng hồ thật không tua được, nên các bước phụ thuộc ngày (hạn 17, kỳ lương, thử thách 6 tháng) chỉ kiểm được khi tới ngày.</li>
<li>Bản chạy tự động gọi thẳng chức năng ghi dưới mỗi kết quả. Nó kiểm hệ thống, chưa kiểm việc Claude hiểu câu nói.</li>
<li>Mọi người, số tiền và lịch nghỉ lễ đều là dữ liệu giả định.</li></ul></div>
<p class="pick" style="padding:20px 0"><label for="who">Chỉ xem các bước của</label><select id="who"><option value="">tất cả vai trò</option>{options}</select></p></div></section>
{body}
<section id="them" class="band"><div class="in"><h2>Vai trò và phạm vi</h2><p class="lead">Ai tham gia kịch bản, và phần nào của hệ thống nằm ngoài.</p>
<table class="stack"><thead><tr><th>Vai trò</th><th>Người trong kịch bản</th><th>Mã vai trò</th><th>Tham gia</th></tr></thead><tbody>{roles}</tbody></table>
<h3>{len(skipped)} chức năng ngoài kịch bản này</h3><p class="lead" style="margin-top:0">Đây là việc cấu hình hoặc tình huống không xảy ra với Mai. Mỗi chức năng có bài kiểm riêng.</p>
<table class="stack"><thead><tr><th>Việc</th><th>Chức năng</th><th>Bài kiểm</th></tr></thead><tbody>{outside}</tbody></table></div></section></main>
<script>{{
const pick=document.getElementById('who');
pick.addEventListener('change',()=>{{for(const li of document.querySelectorAll('.steps li'))li.hidden=!!pick.value&&li.dataset.who!==pick.value;
for(const s of document.querySelectorAll('main section[id^=c]'))s.hidden=!s.querySelector('li:not([hidden])')}});
}}</script></body></html>"""
    Path(path).write_text(html, encoding="utf-8")
    print(f"Đã ghi {path}")
