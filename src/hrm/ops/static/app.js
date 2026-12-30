// Màn hình chỉ xem. Mọi chữ từ máy chủ đi qua textContent, không ghép HTML.
const $ = (id) => document.getElementById(id);
const REFRESH = 60_000;
const nf = new Intl.NumberFormat('vi-VN');
const TZ = { timeZone: 'Asia/Ho_Chi_Minh' };
const fmt = (o) => { const f = new Intl.DateTimeFormat('vi-VN', { ...TZ, ...o }); return (v) => f.format(new Date(v)); };
const clock = fmt({ hour: '2-digit', minute: '2-digit' });
const hhmmss = fmt({ hour: '2-digit', minute: '2-digit', second: '2-digit' });
const dayMonth = fmt({ day: '2-digit', month: '2-digit' });
const stamp = (v) => `${clock(v)} ${dayMonth(v)}`;
const LEVEL = { critical: 'Khẩn cấp', serious: 'Cần xử lý', warning: 'Lưu ý' };

function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k in e ? (e[k] = v) : e.setAttribute(k, v);
  e.append(...kids.filter((k) => k != null));
  return e;
}
function svg(tag, attrs = {}, text) {
  const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text != null) e.textContent = text;
  return e;
}
function table(box, cols, rows, empty) {
  if (!rows.length) return box.replaceChildren(el('p', { className: 'empty' }, empty));
  box.replaceChildren(el('table', {},
    el('thead', {}, el('tr', {}, ...cols.map((c) => el('th', { scope: 'col', className: c.cls || '' }, c.name)))),
    el('tbody', {}, ...rows.map((r) => el('tr', {}, ...cols.map((c) => el('td', { className: c.cls || '' }, c.get(r))))))));
}
// Hình khác nhau cho từng mức, không chỉ dựa vào màu
function icon(level) {
  const s = svg('svg', { width: 14, height: 14, viewBox: '0 0 14 14', 'aria-hidden': 'true' });
  const shape = { critical: ['path', { d: 'M4 0h6l4 4v6l-4 4H4l-4-4V4z' }], serious: ['path', { d: 'M7 0l7 7-7 7-7-7z' }], warning: ['path', { d: 'M7 1l7 12H0z' }] }[level];
  const e = svg(...shape);
  e.style.fill = `var(--${level})`;
  s.append(e);
  return s;
}

// ----- Biểu đồ -----
const tip = $('tip');
function showTip(x, y, title, items) {
  tip.replaceChildren(el('p', {}, title), ...items.map(([v, name]) => el('div', {}, el('i', { className: 'k-calls' }), el('b', {}, v), name)));
  tip.hidden = false;
  const b = tip.getBoundingClientRect();
  tip.style.left = `${Math.max(4, x + 12 + b.width < innerWidth ? x + 12 : x - b.width - 12)}px`;
  tip.style.top = `${Math.max(4, Math.min(y + 12, innerHeight - b.height - 4))}px`;
}
const hideTip = () => { tip.hidden = true; };

function niceMax(v) {
  if (v <= 4) return 4;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 4, 6, 8, 10].map((k) => k * p).find((k) => k >= v && k % 4 === 0) ?? Math.ceil(v / 4) * 4;
}
const monthLabel = (m) => `${m.slice(5, 7)}/${m.slice(2, 4)}`;

function joinedChart(box, rows) {
  const open = box.querySelector('details')?.open ?? false;
  const W = Math.max(280, box.clientWidth - 34), H = 190, L = 38, R = 12, B = 22, T = 18, plot = H - B - T;
  const max = niceMax(Math.max(...rows.map((r) => r.count)));
  const y = (v) => T + plot * (1 - v / max), band = (W - L - R) / rows.length, w = Math.min(24, band * 0.66);
  const s = svg('svg', { viewBox: `0 0 ${W} ${H}`, role: 'group', 'aria-label': 'Nhân sự vào làm theo tháng' });
  for (let i = 0; i <= 4; i++) {
    const v = (max / 4) * i;
    s.append(svg('line', { class: i ? 'grid' : 'axis', x1: L, x2: W, y1: y(v), y2: y(v) }), svg('text', { x: L - 6, y: y(v) + 4, 'text-anchor': 'end' }, nf.format(v)));
  }
  const every = Math.ceil(44 / band);
  rows.forEach((r, i) => {
    const x = L + band * i + (band - w) / 2, top = y(r.count), h = y(0) - top, c = Math.min(4, h);
    if (r.count) s.append(svg('path', { class: 'f-calls', d: `M${x},${y(0)}V${top + c}q0,${-c} ${c},${-c}H${x + w - c}q${c},0 ${c},${c}V${y(0)}Z` }));
    if ((rows.length - 1 - i) % every === 0) s.append(svg('text', { x: L + band * (i + 0.5), y: H - 5, 'text-anchor': 'middle' }, monthLabel(r.month)));
    const hit = svg('rect', { class: 'hit', x: L + band * i, y: T, width: band, height: plot, tabindex: 0, role: 'img', 'aria-label': `Tháng ${monthLabel(r.month)}: ${r.count} người` });
    const show = () => { const a = hit.getBoundingClientRect(); showTip(a.right, a.top, `Tháng ${monthLabel(r.month)}`, [[nf.format(r.count), 'người vào làm']]); };
    for (const e of ['pointerenter', 'focus']) hit.addEventListener(e, show);
    for (const e of ['pointerleave', 'blur']) hit.addEventListener(e, hideTip);
    s.append(hit);
  });
  const data = el('div');
  table(data, [{ name: 'Tháng', get: (r) => monthLabel(r.month) }, { name: 'Người vào làm', cls: 'num', get: (r) => nf.format(r.count) }], [...rows].reverse(), '');
  box.replaceChildren(el('figcaption', {}, 'Nhân sự vào làm theo tháng'), el('p', { className: 'legend' }, '12 tháng gần nhất, theo ngày vào làm'), s, el('details', { open }, el('summary', {}, 'Xem dạng bảng'), data));
}

// Đường 24 giờ của một số đo; trục đứng luôn 0-100% để so được giữa các máy
function spark(points, key, name, now) {
  const pts = points.filter((p) => p[key] != null).map((p) => ({ t: +new Date(p.at), v: p[key] }));
  const s = svg('svg', { class: 'spark', viewBox: '0 0 100 40', preserveAspectRatio: 'none', role: 'img' });
  s.append(svg('line', { class: 'axis', x1: 0, x2: 100, y1: 39.5, y2: 39.5, 'vector-effect': 'non-scaling-stroke' }));
  if (!pts.length) return s;
  const t1 = +new Date(now), t0 = t1 - 86_400_000, X = (t) => Math.min(100, Math.max(0, ((t - t0) / (t1 - t0)) * 100)), Y = (v) => 38 - Math.min(100, v) * 0.36;
  // Mất số liệu quá 45 phút thì ngắt đường, không nối liền như thể vẫn có
  const runs = [];
  pts.forEach((p, i) => { if (!i || p.t - pts[i - 1].t > 2_700_000) runs.push([]); runs.at(-1).push(p); });
  for (const r of runs) {
    const d = r.map((p) => `${X(p.t).toFixed(2)},${Y(p.v).toFixed(2)}`).join('L');
    s.append(svg('path', { class: 'area', d: `M${X(r[0].t)},39.5L${d}L${X(r.at(-1).t)},39.5Z` }), svg('path', { class: 'line', d: r.length > 1 ? `M${d}` : `M${d}l0.4,0` }));
  }
  s.setAttribute('aria-label', `${name} 24 giờ qua, từ ${pct(Math.min(...pts.map((p) => p.v)))} đến ${pct(Math.max(...pts.map((p) => p.v)))}`);
  const cross = svg('line', { class: 'cross', y1: 0, y2: 40 });
  cross.style.visibility = 'hidden';
  s.append(cross);
  s.addEventListener('pointermove', (e) => {
    const b = s.getBoundingClientRect(), t = t0 + ((e.clientX - b.left) / b.width) * (t1 - t0);
    const p = pts.reduce((a, q) => (Math.abs(q.t - t) < Math.abs(a.t - t) ? q : a));
    cross.setAttribute('x1', X(p.t)); cross.setAttribute('x2', X(p.t)); cross.style.visibility = '';
    showTip(e.clientX, b.bottom - 8, stamp(p.t), [[pct(p.v), name]]);
  });
  s.addEventListener('pointerleave', () => { cross.style.visibility = 'hidden'; hideTip(); });
  return s;
}
const pct = (v) => `${Math.round(v)}%`;
const worst = (v, [warn, serious, critical]) => (v >= critical ? 'critical' : v >= serious ? 'serious' : v >= warn ? 'warning' : null);
const METRICS = [['cpu', 'CPU', [101, 90, 101]], ['mem', 'RAM', [101, 90, 101]], ['disk', 'Ổ đĩa', [80, 90, 95]]];

function serverCard(s, now) {
  const silent = !s.cloud && new Date(now) - new Date(s.last) > 300_000;
  return el('article', { className: 'card server' },
    el('header', {}, el('h3', {}, s.name), silent ? el('span', { className: 'level' }, icon('critical'), `Mất liên lạc từ ${stamp(s.last)}`) : el('span', { className: 'muted' }, `Số liệu lúc ${clock(s.last)}`)),
    ...METRICS.map(([k, name, limits]) => {
      const v = s.current[k];
      if (v == null) return el('div', { className: 'metric' }, el('span', {}, name), el('span', { className: 'muted' }, k === 'disk' ? 'Dịch vụ này không có ổ đĩa riêng' : 'Chưa có số liệu'));
      const level = silent ? null : worst(k === 'cpu' ? s.cpu_15m ?? 0 : v, limits);
      return el('div', { className: 'metric' }, el('span', {}, name), spark(s.points, k, name, now), el('span', { className: `now${silent ? ' muted' : ''}` }, level && icon(level), silent ? 'Chưa rõ' : pct(v)),
        s.peak[k] == null ? null : el('small', {}, `Cao nhất 24 giờ: ${pct(s.peak[k])}`));
    }));
}

// ----- Vẽ -----
let last = null;
function render(d) {
  last = d;
  hideTip();
  $('user').textContent = d.user;
  const n = d.issues.length;
  $('headline').textContent = n ? `${n} việc cần chú ý` : 'Hệ thống hoạt động bình thường';
  document.title = `${n ? `(${n}) ` : ''}Vận hành hệ thống nhân sự`;
  $('issues').replaceChildren(...d.issues.map((i) => el('li', {}, el('span', { className: 'level' }, icon(i.level), LEVEL[i.level]), el('strong', {}, i.title), el('p', { className: 'muted' }, i.action))));

  const p = d.people;
  $('tiles').replaceChildren(...[['Tổng nhân sự', p.total], ['Vào làm tháng này', p.joined_month], ['Hồ sơ mới nhập, 7 ngày', p.added_7d], ['Sắp vào làm', p.joining_soon]]
    .map(([k, v]) => el('div', {}, el('dt', {}, k), el('dd', {}, nf.format(v)))));
  joinedChart($('c-joined'), d.joined);

  $('servers').replaceChildren(...(d.servers.length ? d.servers.map((s) => serverCard(s, d.now)) : [el('p', { className: 'empty' }, 'Chưa có máy chủ nào gửi số liệu. Cách cài agent hoặc nối Google Cloud: docs/OPERATIONS.md.')]));

  $('access-count').textContent = `${nf.format(d.access.length)} người`;
  const num = (name, k) => ({ name, cls: 'num', get: (r) => nf.format(r[k]) });
  table($('access'), [{ name: 'Người dùng', get: (r) => r.name || '(chưa có tài khoản)' }, { name: 'Tài khoản', get: (r) => r.username || '' },
    { name: 'Truy cập qua', get: (r) => [r.claude && 'Claude', r.ops && 'Màn hình vận hành'].filter(Boolean).join(', ') },
    { name: 'Lần đầu', cls: 'num', get: (r) => clock(r.first) }, { name: 'Gần nhất', cls: 'num', get: (r) => clock(r.last) }, num('Số lượt', 'calls'), num('Bị từ chối', 'denied')], d.access, 'Hôm nay chưa có ai truy cập.');
}

let seq = 0, good = null, timer;
async function load() {
  clearTimeout(timer);
  const mine = ++seq, main = $('main');
  main.setAttribute('aria-busy', 'true');
  let error = null;
  try {
    const r = await fetch('/api/overview', { signal: AbortSignal.timeout(20_000) });
    if (r.status === 401) return location.assign('/login');
    const d = await r.json();
    if (mine !== seq) return;
    if (r.ok) {
      $('body').hidden = false;
      render(d);
      good = d.now;
    } else error = d.error;
    if (r.status === 403) $('body').hidden = true;
  } catch { error = 'Không kết nối được máy chủ vận hành.'; }
  if (mine !== seq) return;
  if (error) {
    $('headline').textContent = error;
    $('issues').replaceChildren();
    document.title = '(!) Vận hành hệ thống nhân sự';
  }
  $('updated').textContent = good ? `${error ? 'Số liệu cũ, lúc' : 'Cập nhật lúc'} ${hhmmss(good)}` : '';
  $('updated').classList.toggle('stale', !!error);
  main.setAttribute('aria-busy', 'false');
  timer = setTimeout(() => (document.hidden ? null : load()), REFRESH);
}
$('refresh').addEventListener('click', load);
document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
let resize;
addEventListener('resize', () => { hideTip(); clearTimeout(resize); resize = setTimeout(() => last && !$('body').hidden && render(last), 150); });
load();
