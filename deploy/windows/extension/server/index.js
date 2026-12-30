// Cầu nối Claude Desktop (stdin/stdout) <-> máy chủ HRM trong mạng nội bộ.
//
// Chưa đăng nhập thì chỉ dùng được tool hrm_login: tool này mở trang đăng nhập của HRM trong trình duyệt, người dùng nhập tên và mật khẩu ở đó,
// rồi trình duyệt mang mã một lần về đây (127.0.0.1) để đổi lấy token. Tiện ích và Claude không thấy mật khẩu.
// Token chỉ nằm trong bộ nhớ: thoát Claude Desktop là phải đăng nhập lại.
//
// Lời gọi mạng đi qua curl.exe có sẵn trong Windows 10/11 vì nó dùng kho chứng chỉ của Windows, nơi đã có CA nội bộ.
"use strict";
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const { spawn } = require("node:child_process");
const path = require("node:path");
const readline = require("node:readline");

const MCP_URL = process.env.HRM_URL || "";
const AUTH_URL = (process.env.HRM_AUTH_URL || "").replace(/\/+$/, "");
const CURL = process.platform === "win32" ? path.join(process.env.SystemRoot || "C:\\Windows", "System32", "curl.exe") : "curl";
const CLIENT = "hrm-desktop";
const INSTRUCTIONS = fs.readFileSync(path.join(__dirname, "instructions.txt"), "utf8").trim();
const VERSIONS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"];

class Problem extends Error {}
const say = (text) => process.stderr.write(`[hrm] ${text}\n`);

const quote = (v) => `"${String(v).replace(/[\\"]/g, "\\$&").replace(/\n/g, "\\n").replace(/\r/g, "\\r").replace(/\t/g, "\\t")}"`;

// http chỉ được dùng với chính máy này (chạy thử): token không ra khỏi máy
const LOCAL = /^http:\/\/(localhost|127\.0\.0\.1)(:\d{1,5})?(\/|$)/;

/** Một lời gọi HTTPS. Tham số đi qua stdin của curl nên không hiện trong danh sách tiến trình. */
function curl(options) {
  const lines = [
    ["proto", LOCAL.test(Object.fromEntries(options).url) ? "=http" : "=https"], ["noproxy", "*"], ["connect-timeout", 10], ["max-time", 300], ["write-out", "\n%{http_code}"],
    ...options,
  ].map(([k, v]) => (v === true ? k : `${k} = ${quote(v)}`));
  return new Promise((resolve, reject) => {
    // -q phải đứng đầu: bỏ qua .curlrc của người dùng, nơi có thể tắt kiểm chứng chỉ
    const p = spawn(CURL, ["-q", "--silent", "--show-error", "--config", "-"], { windowsHide: true });
    const out = [], err = [];
    p.stdout.on("data", (d) => out.push(d));
    p.stderr.on("data", (d) => err.push(d));
    p.stdin.on("error", () => {}); // curl thoát sớm; mã thoát nói rõ hơn
    p.on("error", () => reject(new Problem("Không chạy được curl.exe của Windows. Cần Windows 10 bản 1803 trở lên.")));
    p.on("close", (code) => {
      if (code !== 0) {
        say(`curl ${code}: ${Buffer.concat(err).toString().trim()}`);
        const why = { 6: "không tìm thấy tên máy chủ", 7: "máy chủ không trả lời", 28: "quá thời gian chờ", 35: "lỗi TLS", 60: "chứng chỉ của máy chủ không được máy này tin cậy" }[code];
        return reject(new Problem(`Không kết nối được hệ thống nhân sự (${why || `curl ${code}`}). Kiểm tra mạng công ty hoặc VPN.`));
      }
      const text = Buffer.concat(out).toString();
      const cut = text.lastIndexOf("\n");
      resolve({ status: Number(text.slice(cut + 1)), body: text.slice(0, cut) });
    });
    p.stdin.end(lines.join("\n") + "\n");
  });
}

// ----- Đăng nhập -----
let session = null; // { access, until, refresh }
let refreshing = null, attempt = null;
class LoggedOut extends Problem {}
const LOGIN_AGAIN = "Chưa đăng nhập hoặc phiên đã hết hạn. Gọi tool hrm_login để người dùng đăng nhập trên trang của hệ thống nhân sự.";

async function post(where, form) {
  return curl([["url", AUTH_URL + where], ["data-raw", new URLSearchParams({ client_id: CLIENT, ...form }).toString()]]);
}

async function grant(form) {
  const r = await post("/token", form);
  if (r.status === 400) return false;
  let b = {};
  try { b = JSON.parse(r.body); } catch { /* báo theo mã HTTP bên dưới */ }
  if (r.status !== 200 || !b.access_token) throw new Problem(`Dịch vụ đăng nhập đang gặp lỗi (${r.status}). Thử lại sau ít phút.`);
  session = { access: b.access_token, until: Date.now() + (b.expires_in - 60) * 1000, refresh: b.refresh_token };
  return true;
}

async function bearer() {
  if (!session) throw new LoggedOut(LOGIN_AGAIN);
  if (Date.now() >= session.until) {
    refreshing ??= grant({ grant_type: "refresh_token", refresh_token: session.refresh }).then((ok) => { if (!ok) session = null; }).finally(() => { refreshing = null; });
    await refreshing;
    if (!session) throw new LoggedOut(LOGIN_AGAIN);
  }
  return session.access;
}

const page = (title, text) => `<!doctype html><html lang="vi"><meta charset="utf-8"><title>${title}</title><body style="font:18px/1.5 system-ui;max-width:32em;margin:20vh auto;padding:0 16px"><h1>${title}</h1><p>${text}</p></body></html>`;

function openBrowser(url) {
  const [cmd, args] = process.platform === "win32"
    ? [path.join(process.env.SystemRoot || "C:\\Windows", "System32", "rundll32.exe"), ["url.dll,FileProtocolHandler", url]]
    : [process.platform === "darwin" ? "open" : "xdg-open", [url]];
  const p = spawn(cmd, args, { stdio: "ignore", detached: true });
  p.on("error", () => say("Không mở được trình duyệt."));
  p.unref();
}

/** Mở trang đăng nhập. Trả về { url, done }; `done` thành true khi đăng nhập xong, false khi hết 5 phút. */
async function startLogin() {
  const random = () => crypto.randomBytes(32).toString("base64url");
  const verifier = random(), state = random();
  let finish;
  const done = new Promise((r) => { finish = r; });
  const server = http.createServer(async (req, res) => {
    const u = new URL(req.url, "http://127.0.0.1");
    const reply = (code, title, text) => {
      res.writeHead(code, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "referrer-policy": "no-referrer", "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'", connection: "close" });
      res.end(page(title, text));
    };
    if (u.pathname !== "/callback" || u.searchParams.get("state") !== state) return reply(404, "Không có trang này", "");
    try {
      const ok = await grant({ grant_type: "authorization_code", code: u.searchParams.get("code") || "", code_verifier: verifier, redirect_uri: redirect });
      if (!ok) return reply(400, "Chưa đăng nhập được", "Mã đăng nhập đã hết hạn. Hãy quay lại Claude và đăng nhập lại.");
      catalog = null;
      reply(200, "Đã đăng nhập", "Bạn có thể đóng trang này và quay lại Claude.");
      changed();
      finish(true);
    } catch (e) {
      say(e.message);
      reply(502, "Chưa đăng nhập được", "Không kết nối được hệ thống nhân sự. Hãy quay lại Claude và thử lại.");
    }
  });
  await new Promise((ok, no) => server.once("error", no).listen(0, "127.0.0.1", ok));
  const redirect = `http://127.0.0.1:${server.address().port}/callback`;
  const timer = setTimeout(() => finish(false), 300_000);
  done.then(() => { clearTimeout(timer); server.close(); attempt = null; });
  const url = `${AUTH_URL}/login?` + new URLSearchParams({
    client_id: CLIENT, response_type: "code", redirect_uri: redirect, state,
    code_challenge: crypto.createHash("sha256").update(verifier).digest("base64url"), code_challenge_method: "S256" });
  openBrowser(url);
  return { url, done };
}

// ----- MCP -----
const write = (msg) => process.stdout.write(JSON.stringify({ jsonrpc: "2.0", ...msg }) + "\n");
const text = (t, isError = false) => ({ content: [{ type: "text", text: t }], isError });
const OWN = [
  { name: "hrm_login", title: "Đăng nhập hệ thống nhân sự", inputSchema: { type: "object", properties: {} },
    description: "Mở trang đăng nhập của hệ thống nhân sự trong trình duyệt của người dùng. Không có tham số: không bao giờ hỏi hay nhận mật khẩu trong cuộc trò chuyện. Cũng dùng để đổi sang tài khoản khác.",
    annotations: { title: "Đăng nhập hệ thống nhân sự", readOnlyHint: false, destructiveHint: false, openWorldHint: false } },
  { name: "hrm_logout", title: "Đăng xuất hệ thống nhân sự", inputSchema: { type: "object", properties: {} },
    description: "Kết thúc phiên làm việc với hệ thống nhân sự trên máy này.",
    annotations: { title: "Đăng xuất hệ thống nhân sự", readOnlyHint: false, destructiveHint: false, openWorldHint: false } },
];
// Có ứng dụng (như cửa sổ Chat của Claude Desktop) không tải lại danh sách tool sau khi đăng nhập. Ba tool này luôn có mặt nên không cần tải lại.
// Đọc và ghi tách riêng: người dùng cho phép tự động tra cứu thì không vô tình cho phép luôn việc ghi, duyệt.
const CALL = { type: "object", required: ["tool"], properties: {
  tool: { type: "string", description: "Tên chức năng, lấy từ hrm_tools" },
  arguments: { type: "object", description: "Tham số, đúng theo inputSchema mà hrm_tools trả về" } } };
const GENERIC = [
  { name: "hrm_tools", title: "Xem chức năng nhân sự", inputSchema: { type: "object", properties: { tool: { type: "string", description: "Bỏ trống để xem danh sách; điền tên để xem mô tả và tham số" } } },
    description: "Các chức năng nhân sự mà người đang đăng nhập được dùng (hồ sơ, phép, chấm công, lương, duyệt đơn...). Dùng khi không thấy sẵn tool nghiệp vụ. Xem tham số của một chức năng trước khi gọi nó.",
    annotations: { title: "Xem chức năng nhân sự", readOnlyHint: true, openWorldHint: false } },
  { name: "hrm_read", title: "Tra cứu nhân sự", inputSchema: CALL,
    description: "Chạy một chức năng chỉ đọc của hệ thống nhân sự, ví dụ my_task_list, leave_request_list. Không chạy được chức năng ghi. Nếu tool cùng tên đã có sẵn thì gọi thẳng tool đó.",
    annotations: { title: "Tra cứu nhân sự", readOnlyHint: true, openWorldHint: false } },
  { name: "hrm_write", title: "Ghi hoặc duyệt trong hệ thống nhân sự", inputSchema: CALL,
    description: "Chạy một chức năng có thay đổi dữ liệu: tạo, sửa, trình, duyệt, huỷ. Trước khi gọi phải tóm tắt điều sắp làm và được người dùng đồng ý. Nếu tool cùng tên đã có sẵn thì gọi thẳng tool đó.",
    annotations: { title: "Ghi hoặc duyệt trong hệ thống nhân sự", readOnlyHint: false, destructiveHint: true, openWorldHint: false } },
];
const BEFORE_LOGIN = [OWN[0], ...GENERIC];
let catalog = null; // tên -> tool của người đang đăng nhập
let version = VERSIONS.at(-1), nextId = 0;

async function upstream(method, params) {
  const id = `hrm-${++nextId}`;
  const send = async () => {
    const h = [`Authorization: Bearer ${await bearer()}`, "Content-Type: application/json", "Accept: application/json, text/event-stream", `MCP-Protocol-Version: ${version}`];
    return curl([["url", MCP_URL], ...h.map((x) => ["header", x]), ["data-raw", JSON.stringify({ jsonrpc: "2.0", id, method, params })]]);
  };
  let r = await send();
  if (r.status === 401 && session) { // bị chặn trước khi chạy tool, nên gửi lại không sợ làm hai lần
    session.until = 0;
    r = await send();
  }
  let b;
  try { b = JSON.parse(r.body); } catch { /* báo theo mã HTTP bên dưới */ }
  if (b?.jsonrpc !== "2.0" || b.id !== id) throw new Problem(`Hệ thống nhân sự trả về lỗi ${r.status}.`);
  return b; // có result hoặc error
}

async function loadCatalog() {
  const all = new Map();
  let cursor;
  do {
    const b = await upstream("tools/list", cursor ? { cursor } : {});
    if (!b.result) throw new Problem("Không đọc được danh sách chức năng của hệ thống nhân sự.");
    for (const t of b.result.tools) all.set(t.name, t);
    cursor = b.result.nextCursor;
  } while (cursor);
  return (catalog = all);
}

/** Tìm một chức năng; chưa thấy thì tải lại một lần vì quyền có thể vừa được cấp. */
async function lookup(name) {
  const t = catalog?.get(name) ?? (await loadCatalog()).get(name);
  if (!t) throw new Problem(`Người đang đăng nhập không có chức năng "${name}". Gọi hrm_tools để xem danh sách.`);
  return t;
}
const reads = (t) => t.annotations?.readOnlyHint === true; // không rõ thì coi là ghi

async function describe(name) {
  if (name) return text(JSON.stringify(await lookup(name)));
  const list = [...(await loadCatalog()).values()].map((t) => ({ tool: t.name, title: t.title, run_with: reads(t) ? "hrm_read" : "hrm_write" }));
  return text(JSON.stringify({ tools: list }));
}

async function relay(via, p) {
  if (typeof p.tool !== "string" || !p.tool) throw new Problem("Thiếu tên chức năng (tool). Gọi hrm_tools để xem danh sách.");
  const right = reads(await lookup(p.tool)) ? "hrm_read" : "hrm_write";
  if (via !== right) throw new Problem(`"${p.tool}" phải gọi bằng ${right}.` + (right === "hrm_write" ? " Chức năng này thay đổi dữ liệu, cần người dùng đồng ý trước." : ""));
  return upstream("tools/call", { name: p.tool, arguments: p.arguments || {} });
}

async function logout() {
  const old = session;
  session = catalog = null;
  if (old) await post("/logout", { refresh_token: old.refresh });
}

async function login() {
  if (session) await logout().catch((e) => say(e.message)); // đổi người: phiên cũ kết thúc trước
  const again = attempt !== null;
  attempt ??= startLogin().catch((e) => { attempt = null; throw e; });
  const { url, done } = await attempt;
  if (again) openBrowser(url); // người dùng có thể đã đóng trang lần trước
  // Chờ ngắn hơn giới hạn thời gian của Claude; đăng nhập xong sau đó vẫn được nhận
  const ok = await Promise.race([done, new Promise((r) => setTimeout(r, 45_000).unref())]);
  if (!ok) return text(`Đang chờ người dùng đăng nhập trên trình duyệt. Trang chưa mở thì đưa người dùng địa chỉ này để tự mở trên chính máy này: ${url}\nĐăng nhập xong, người dùng nhắn lại để tiếp tục.`);
  const me = await upstream("tools/call", { name: "whoami", arguments: {} });
  return text(`Đã đăng nhập. Tài khoản:\n${me.result?.content?.[0]?.text ?? "không đọc được"}\nNếu chưa thấy các tool nghiệp vụ, dùng hrm_tools, hrm_read và hrm_write; không cần mở cuộc trò chuyện mới.`);
}

async function answer(msg) {
  const p = msg.params || {};
  switch (msg.method) {
    case "initialize":
      if (VERSIONS.includes(p.protocolVersion)) version = p.protocolVersion;
      return { result: { protocolVersion: version, capabilities: { tools: { listChanged: true } }, serverInfo: { name: "hrm", title: "Quản trị nhân sự", version: "0.3.0" }, instructions: INSTRUCTIONS } };
    case "ping":
      return { result: {} };
    case "tools/list": {
      if (!session) return { result: { tools: BEFORE_LOGIN } };
      const b = await upstream("tools/list", p);
      return b.result ? { result: { ...b.result, tools: p.cursor ? b.result.tools : [...OWN, ...GENERIC, ...b.result.tools] } } : { error: b.error };
    }
    case "tools/call": {
      if (p.name === "hrm_login") return { result: await login() };
      if (p.name === "hrm_logout") { await logout(); changed(); return { result: text("Đã đăng xuất.") }; }
      if (p.name === "hrm_tools") return { result: await describe(p.arguments?.tool) };
      const b = p.name === "hrm_read" || p.name === "hrm_write" ? await relay(p.name, p.arguments || {})
        : await upstream("tools/call", { name: p.name, arguments: p.arguments || {} });
      return b.result ? { result: b.result } : { error: b.error };
    }
    default:
      return { error: { code: -32601, message: "Không hỗ trợ." } };
  }
}
const changed = () => write({ method: "notifications/tools/list_changed" });

async function handle(line) {
  let msg;
  try { msg = JSON.parse(line); } catch { return say("Bỏ qua một dòng không phải JSON."); }
  if (msg?.id === undefined || !msg.method) return; // thông báo: máy chủ không giữ trạng thái nên không cần chuyển
  let out;
  try {
    out = await answer(msg);
  } catch (e) {
    const why = e instanceof Problem ? e.message : "Lỗi trong tiện ích HRM.";
    say(e instanceof Problem ? why : String(e.stack));
    if (msg.method === "tools/call") out = { result: text(why, true) };
    else if (e instanceof LoggedOut) out = { result: { tools: BEFORE_LOGIN } };
    else out = { error: { code: -32000, message: why } };
  }
  write({ id: msg.id, ...out });
}

for (const [name, url] of [["HRM_URL", MCP_URL], ["HRM_AUTH_URL", AUTH_URL]]) {
  if (!/^https:\/\/[^\s/]+/.test(url) && !LOCAL.test(url)) {
    say(`${name} phải là địa chỉ https (http chỉ dùng được với localhost).`);
    process.exit(1);
  }
}
const running = new Set();
readline.createInterface({ input: process.stdin }).on("line", (line) => {
  if (!line.trim()) return;
  const job = handle(line);
  running.add(job);
  job.finally(() => running.delete(job));
}).on("close", async () => {
  if (!attempt) await Promise.all(running); // Claude đóng ống: trả nốt các lời gọi đang chạy rồi thoát
  await logout().catch(() => {});
  process.exit(0);
});
