"use strict";
const root = document.getElementById("root"),
  dialog = document.getElementById("dialog"),
  dialogBody = document.getElementById("dialog-body");
let user = null,
  pages = [],
  current = null,
  view = null,
  nav = null,
  ticket = 0,
  timer = 0;
const digits = new Intl.NumberFormat("zh-CN");
// 优化说明（yxl-0.011-ha-rc.1）：轻量前端会话内 SWR 读缓存（仅缓存当前登录用户的只读概览快照，任何写操作自动清空），
// 配合骨架屏消除切页时的空白“正在读取数据…”等待卡顿。
const swrCache = new Map();
function swrKey(path) {
  return (user?.username || "") + "|" + path;
}
function clearSwrCache() {
  swrCache.clear();
}
function pageSkeleton(kind) {
  const wrap = el("div", "sk-wrap");
  wrap.setAttribute("aria-busy", "true");
  wrap.setAttribute("aria-label", "正在加载页面数据");
  if (kind === "dashboard") {
    const cards = el("div", "metrics home-metrics sk-metrics");
    for (let i = 0; i < 5; i++) cards.append(el("div", "sk-card sk-shimmer"));
    const charts = el("div", "home-charts");
    charts.append(el("div", "sk-panel sk-chart sk-shimmer"), el("div", "sk-panel sk-chart sk-shimmer"));
    const lower = el("div", "grid2 home-secondary");
    lower.append(el("div", "sk-panel sk-table sk-shimmer"), el("div", "sk-panel sk-table sk-shimmer"));
    return append(wrap, cards, charts, lower);
  }
  const bar = el("div", "sk-bar sk-shimmer");
  const body = el("div", "sk-panel sk-table sk-shimmer");
  const body2 = el("div", "sk-panel sk-table sk-shimmer");
  return append(wrap, bar, body, body2);
}
function el(tag, cls, content) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (content !== undefined) n.textContent = content;
  return n;
}
function append(n, ...children) {
  for (const c of children.flat()) if (c != null) n.append(c);
  return n;
}
function btn(title, fn, cls = "") {
  const b = el("button", cls, title);
  b.type = "button";
  b.addEventListener("click", () => Promise.resolve(fn()).catch(showError));
  return b;
}
function mark() {
  const m = el("span", "mark");
  m.setAttribute("aria-hidden", "true");
  return append(m, el("i"), el("i"), el("i"));
}
function brand() {
  return append(el("div", "brand"), mark(), el("span", "", "ObsHub"));
}
function note(s) {
  return el("p", "note", s);
}
function message(s) {
  return el("div", "error", s);
}
function toast(s) {
  const t = document.getElementById("toast");
  t.textContent = s;
  t.classList.add("on");
  clearTimeout(timer);
  timer = setTimeout(() => t.classList.remove("on"), 3200);
}
function showError(e) {
  const box = dialog.open ? (dialogBody.querySelector(".modal-scroll") || dialogBody) : view || root;
  box.querySelector(".action-error")?.remove();
  const n = message(e.message || "请求失败");
  n.classList.add("action-error");
  box.prepend(n);
}
if (dialog && !dialog.dataset.backdropBound) {
  dialog.dataset.backdropBound = "1";
  dialog.addEventListener("click", (e) => {
    if (e.target === dialog && !dialogBody.querySelector("form")) {
      dialog.close();
    }
  });
}
function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text).catch(() => copyTextFallback(text));
  }
  return copyTextFallback(text);
}
function copyTextFallback(text) {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.cssText = "position:fixed;left:-9999px;top:-9999px;opacity:0;";
  document.body.appendChild(ta);
  ta.select();
  try {
    document.execCommand("copy");
  } finally {
    ta.remove();
  }
  return Promise.resolve();
}
let activeDrawerKeyHandler = null;
function clearDrawerKeyHandler() {
  if (activeDrawerKeyHandler) {
    document.removeEventListener("keydown", activeDrawerKeyHandler);
    activeDrawerKeyHandler = null;
  }
}
dialog.addEventListener("close", clearDrawerKeyHandler);

function modal(title, ...children) {
  clearDrawerKeyHandler();
  const isDrawer = title === "日志详情" || title === "原始日志";
  const isWide = title.startsWith("关联日志") || title.includes("配置预览");
  const isCompactPref = isDrawer && localStorage.getItem("obshub_ld_drawer_mode") === "compact";
  dialog.classList.toggle("modal-drawer", isDrawer);
  dialog.classList.toggle("modal-drawer-compact", isCompactPref);
  dialog.classList.remove("modal-drawer-wide");
  dialog.classList.toggle("modal-wide", isWide && !isDrawer);
  const closeBtn = btn("✕ 关闭", () => dialog.close());
  closeBtn.className = "modal-close-btn";
  closeBtn.title = "关闭 (Esc)";
  const headRight = append(el("div", "modal-head-right"), closeBtn);
  const head = append(
    el("header", "modal-head"),
    el("h2", "", title),
    headRight,
  );
  const scroll = el("div", "modal-scroll");
  scroll.append(...children);
  dialogBody.replaceChildren(head, scroll);
  if (!dialog.open) dialog.showModal();
  scroll.scrollTop = 0;
  return { head, headRight, scroll };
}
function download(name, blob) {
  const url = URL.createObjectURL(blob),
    a = el("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
function jsonDownload(name, obj) {
  download(
    name,
    new Blob([JSON.stringify(obj, null, 2)], { type: "application/json" }),
  );
}
async function request(path, method = "GET", body) {
  const u = new URL(path, location.origin);
  if (u.origin !== location.origin || !u.pathname.startsWith("/rd/"))
    throw Error("无效的研发服务地址");
  const opts = {
    method,
    credentials: "same-origin",
    cache: "no-store",
    headers: { Accept: "application/json" },
  };
  const n9eToken = localStorage.getItem("access_token");
  if (n9eToken) {
    opts.headers["Authorization"] = "Bearer " + n9eToken;
  }
  if (method !== "GET") {
    clearSwrCache();
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body || {});
  }
  const res = await fetch(u, opts);
  let data;
  try {
    data = await res.json();
  } catch {
    throw Error("服务返回了无法读取的响应（HTTP " + res.status + "）");
  }
  if (!res.ok) {
    const err = Error(data.error || "HTTP " + res.status);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}
function field(label, type = "text", value = "") {
  const n = el("label", "field"),
    input = el("input");
  input.type = type;
  input.value = value ?? "";
  return [append(n, el("span", "", label), input), input];
}
function openLoginForCurrentPage() {
  if (location.pathname !== "/login") {
    const path = location.pathname + location.search;
    const login = location.pathname.startsWith("/view/") ? "/login?" + new URLSearchParams({next:path}) : "/login";
    history.replaceState({}, "", login);
  }
  return login();
}

function requestedPageAfterLogin() {
  const next = new URLSearchParams(location.search).get("next") || "";
  if (!next.startsWith("/view/")) return "/dashboard";
  const url = new URL(next, location.origin);
  return url.origin === location.origin && /^\/view\/[a-z0-9-]+$/.test(url.pathname)
    ? url.pathname + url.search : "/dashboard";
}

async function login() {
  user = null;
  pages = [];
  view = null;
  const wrap = el("div", "login"),
    f = el("form", "login-card");
  const [ul, u] = field("账号"),
    [pl, p] = field("密码", "password");
  u.name = "username";
  u.autocomplete = "username";
  p.name = "password";
  p.autocomplete = "current-password";
  u.required = p.required = true;
  const extra = el("div"),
    errors = el("div"),
    submit = el("button", "primary", "登录");
  submit.type = "submit";
  let challenge = "",
    answer = null;
  async function refreshChallenge() {
    const c = await request("/rd/captcha");
    challenge = c.challenge;
    const [label, i] = field("验证码　" + c.question);
    answer = i;
    i.inputMode = "numeric";
    i.required = true;
    extra.replaceChildren(label, btn("换一道", refreshChallenge));
  }
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    submit.disabled = true;
    errors.replaceChildren();
    try {
      const d = await request("/rd/login", "POST", {
        username: u.value,
        password: p.value,
        challenge,
        answer: answer?.value || "",
      });
      user = d.user;
      history.replaceState({}, "", requestedPageAfterLogin());
      await openApp();
    } catch (err) {
      errors.append(message(err.message));
      if (err.data?.captcha || answer)
        await refreshChallenge().catch(showError);
    } finally {
      submit.disabled = false;
    }
  });
  append(
    f,
    brand(),
    el("h1", "", "登录工作台"),
    note("使用研发平台账号访问日志与运维数据。"),
    ul,
    pl,
    extra,
    errors,
    submit,
  );
  root.replaceChildren(append(wrap, f));
  u.focus();
}
function uri(p) {
  return p.kind === "dashboard"
    ? "/dashboard"
    : "/view/" + encodeURIComponent(p.id);
}
function navigate(p) {
  if (location.pathname !== uri(p) || location.search)
    history.pushState({}, "", uri(p));
  showPage();
}
function linkPage(p) {
  const a = el("a", "", p.title);
  a.href = uri(p);
  a.dataset.id = p.id;
  a.addEventListener("click", (e) => {
    if (!e.ctrlKey && !e.metaKey && !e.shiftKey) {
      e.preventDefault();
      document.querySelector(".side")?.classList.remove("open");
      navigate(p);
    }
  });
  return a;
}
async function openApp() {
  try {
    user = user || (await request("/rd/session"));
    const menu = await request("/rd/menu");
    pages = menu.items || [];
  } catch (e) {
    if (e.status === 401) {
      return openLoginForCurrentPage();
    }
    root.replaceChildren(
      append(
        el("div", "content"),
        e.data?.mode === "local" ? el("h2", "", "产品授权") : null,
        message(e.message),
        btn("重试", openApp),
        btn("退出登录", logout),
      ),
    );
    return;
  }
  renderWorkspaceShell();
  await showPage();
}
async function logout() {
  await request("/rd/logout", "POST", {});
  history.replaceState({}, "", "/login");
  await login();
}
const keyText = {
  bytes_today: "今日接收（字节）", mean_ingest_bytes_7d: "近七日日均摄取（字节）",
  estimated_retained_bytes: "预计保留量（字节）", retention_days: "保留天数",
  failure_percent: "失败率（%）", indexed_per_minute: "近一分钟索引数", backlog: "积压条数",
  accepted: "接收条数", nickname: "昵称", email: "邮箱", post: "岗位", row_count: "行数",
  file_size: "文件大小", download_url: "下载",
  last_at: "最近活动", description: "说明", cpu_percent:"CPU（%）",memory_percent:"内存（%）",disk_percent:"磁盘（%）",load1:"1分钟负载",
  id: "编号",
  name: "名称",
  description: "说明",
  ts: "日志时间",
  at: "时间",
  actor: "操作人",
  action: "操作",
  detail: "详情",
  result: "结果",
  message: "日志正文",
  level: "级别",
  store_name: "日志库",
  store_id: "日志库 ID",
  snapshot: "快照",
  source_store: "来源日志库 ID",
  target_store: "目标日志库 ID",
  rows_count: "日志条数",
  trace_id: "业务追踪 ID",
  receipt_id: "写入回执 ID",
  events: "日志条数",
  bytes: "字节",
  accepted_today: "今日接收",
  quota_daily: "日配额",
  sample_rate: "采样比例",
  last_event_at: "最近写入",
  enabled: "启用",
  status: "状态",
  state: "状态",
  host: "主机",
  online: "在线",
  last_seen: "最后心跳",
  path: "路径",
  format: "格式",
  kind: "类型",
  updated_at: "更新时间",
  created_at: "创建时间",
  department: "部门",
  username: "账号",
  role: "角色",
  profile_ids: "已分配角色编号",
  scope: "数据范围",
  fields: "结构化字段",
  owner_id: "归属用户",
  period: "周期",
  content: "内容",
  hits: "命中数",
  accepted: "接收",
  sampled: "采样丢弃",
  rejected: "拒绝",
  count: "数量",
  active: "活跃",
  expires: "到期时间",
  issuer: "签发机构",
  model: "模型",
  configured: "已配置",
  agent_id: "Agent ID",
  source: "来源",
  label: "日期",
  parent_id: "父级",
  version: "版本",
  verified: "校验结果",
};
function pretty(v) {
  if (v === null || v === undefined) return "—";
  if (typeof v === "boolean") return v ? "是" : "否";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}
function timestamp(v, withMs = false) {
  if (!v) return "—";
  const date = new Date(typeof v === "number" ? v * 1000 : v);
  if (!Number.isFinite(date.getTime())) return pretty(v);
  const base = date.toLocaleString("zh-CN", { hour12: false });
  return withMs
    ? base + "." + String(date.getMilliseconds()).padStart(3, "0")
    : base;
}
// 优化（yxl-0.019-ha-rc.1）：统一获取浏览器 IANA 时区及 UTC 偏移徽标，确保直方图、筛选框与日志时间口径一致
function browserTimeZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Shanghai";
  } catch {
    return "Asia/Shanghai";
  }
}
function timeZoneBadge(tzName) {
  const tz = tzName || browserTimeZone();
  if (tz === "UTC" || tz === "Etc/UTC") return "UTC";
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: tz,
      timeZoneName: "shortOffset",
    }).formatToParts(new Date());
    const offset = parts.find((p) => p.type === "timeZoneName")?.value || "";
    const utcOffset = offset.replace(/^GMT/, "UTC");
    return utcOffset ? tz + " (" + utcOffset + ")" : tz;
  } catch {
    return tz;
  }
}
function localDateInput(date) {
  if (!date || !Number.isFinite(date.getTime())) return "";
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, -1);
}
function display(k, v) {
  if (typeof v === "boolean") return pretty(v);
  if (
    k === "ts" ||
    k === "at" ||
    k === "expires" ||
    k.endsWith("_at") ||
    ["last_seen", "next_at", "verified"].includes(k)
  )
    return timestamp(v);
  return pretty(v);
}
function pairs(obj) {
  const dl = el("dl", "pairs");
  for (const [k, v] of Object.entries(obj || {})) {
    // Receipt responses retain trace_id as a wire alias for older clients.
    if (k === "trace_id" && v === obj.receipt_id && "accepted" in obj) continue;
    const val = el("dd");
    if (v && typeof v === "object")
      val.append(el("pre", "", JSON.stringify(v, null, 2)));
    else val.textContent = display(k, v);
    append(dl, el("dt", "", keyText[k] || k), val);
  }
  return dl;
}
function table(items, preferred = [], onRow = null, renderValue = display) {
  if (!items.length) return el("div", "empty", "暂无记录");
  items = items.map((item) =>
    item !== null && typeof item === "object" ? item : { value: item },
  );
  const keys = preferred.filter((k) => items.some((i) => k in i));
  const pool = Array.from(new Set(items.slice(0, 20).flatMap(Object.keys)));
  for (const k of pool)
    if (
      !keys.includes(k) &&
      keys.length < 8 &&
      !["fields", "api_key", "token", "source_code", "base64"].includes(k)
    )
      keys.push(k);
  const t = el("table"),
    tr = el("tr");
  keys.forEach((k) => tr.append(el("th", "", keyText[k] || k)));
  append(t, append(el("thead"), tr));
  const body = el("tbody");
  for (const item of items) {
    const row = el("tr", "selectable");
    row.tabIndex = 0;
    row.setAttribute("aria-label", "查看记录 " + (item.id || item.name || ""));
    const open = () =>
      Promise.resolve()
        .then(() => (onRow ? onRow(item) : modal("记录详情", pairs(item))))
        .catch(showError);
    row.onclick = open;
    row.onkeydown = (e) => {
      if (e.key === "Enter") open();
    };
    for (const k of keys) {
      const rendered = renderValue(k, item[k], item);
      const td = el("td");
      if (rendered instanceof Node) {
        td.append(rendered);
      } else {
        td.textContent = rendered == null ? "" : String(rendered);
      }
      td.title = td.textContent;
      row.append(td);
    }
    body.append(row);
  }
  t.append(body);
  return append(el("div", "tablebox"), t);
}
function panel(title, ...children) {
  return append(el("section", "panel"), el("h2", "", title), ...children);
}
function sectionHeading(p) {
  return append(
    el("header", "heading"),
    append(
      el("div"),
      el("h1", "", p.title),
      p.description ? note(p.description) : null,
    ),
  );
}
function metric(title, value) {
  return append(
    el("div", "metric"),
    el("span", "", title),
    el("b", "", digits.format(Number(value) || 0)),
  );
}
// 优化（yxl-0.019-ha-rc.1）：直方图支持按毫秒 ts 与目标时区格式化刻度及悬停提示，并在横轴均匀展示最多 5 个刻度
function bars(series, unit = " 条", opts = {}) {
  if (!series.length) return note("暂无统计数据");
  const chart = el("div", "chart"),
    labels = el("div", "days days-ticks"),
    max = Math.max(1, ...series.map((x) => x.count)),
    tz = opts.timeZone || browserTimeZone(),
    bucket = opts.bucket || "";
  const firstTs = Number.isFinite(series[0]?.ts) ? series[0].ts : null;
  const lastTs = Number.isFinite(series[series.length - 1]?.ts)
    ? series[series.length - 1].ts
    : null;
  const dateKeyFmt = new Intl.DateTimeFormat("zh-CN", {
    timeZone: tz,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
  const multiDay =
    firstTs !== null &&
    lastTs !== null &&
    dateKeyFmt.format(new Date(firstTs)) !== dateKeyFmt.format(new Date(lastTs));
  const tickFmt =
    bucket === "day"
      ? new Intl.DateTimeFormat("zh-CN", { timeZone: tz, month: "2-digit", day: "2-digit" })
      : multiDay
        ? new Intl.DateTimeFormat("zh-CN", {
            timeZone: tz,
            month: "2-digit",
            day: "2-digit",
            hour: "2-digit",
            minute: "2-digit",
            hour12: false,
          })
        : new Intl.DateTimeFormat("zh-CN", {
            timeZone: tz,
            hour: "2-digit",
            minute: "2-digit",
            hour12: false,
          });
  const titleFmt =
    bucket === "day"
      ? dateKeyFmt
      : new Intl.DateTimeFormat("zh-CN", {
          timeZone: tz,
          year: "numeric",
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        });
  const formatPoint = (point, forTitle) => {
    if (Number.isFinite(point.ts)) {
      return (forTitle ? titleFmt : tickFmt).format(new Date(point.ts));
    }
    const label = String(point.label ?? "");
    if (forTitle) return label;
    return label.includes("T") ? label.slice(11, 16) : label.slice(5);
  };
  for (const point of series) {
    const day = el("div", "day"),
      bar = el("i", "bar");
    bar.style.height = (100 * point.count) / max + "%";
    bar.style.minHeight = point.count ? "2px" : "0";
    day.title = formatPoint(point, true) + " · " + digits.format(point.count) + unit;
    append(chart, append(day, bar));
  }
  const tickCount = Math.min(series.length, series.length >= 12 ? 5 : series.length >= 6 ? 3 : 2);
  const tickIndexes = new Set([0, series.length - 1]);
  for (let i = 1; i < tickCount - 1; i++) {
    tickIndexes.add(Math.round((i * (series.length - 1)) / (tickCount - 1)));
  }
  for (const idx of Array.from(tickIndexes).sort((a, b) => a - b)) {
    labels.append(el("span", "", formatPoint(series[idx], false)));
  }
  return append(el("div"), chart, labels);
}
function queryURL(path, args) {
  const u = new URL(path, location.origin);
  for (const [key, val] of Object.entries(args))
    if (val !== "" && val != null) u.searchParams.set(key, String(val));
  return u.pathname + u.search;
}
const exportTaskLabels = new Map([
  ["complete", "已完成"],
  ["running", "导出中"],
  ["queued", "排队中"],
  ["failed", "失败"],
]);
function exportTaskState(item) {
  // Legacy lists without a status field contained only generated files.
  const status = item.status ?? (item.filename ? "complete" : null);
  return { status, label: exportTaskLabels.get(status) ?? "状态未知" };
}
// 统一导出下载入口（v0.4.8）：HEAD 轻量探活失效态后交由浏览器原生流式下载，避免 50MB 文件占用内存
async function downloadExportTask(item) {
  const url = "/rd/exports/" + encodeURIComponent(item.id) + "/download";
  const filename = item?.filename || ("export-" + (item?.id || "logs") + ".csv");
  const headers = {};
  const n9eToken = localStorage.getItem("access_token");
  if (n9eToken) headers["Authorization"] = "Bearer " + n9eToken;
  try {
    const probe = await fetch(url, {
      method: "HEAD",
      credentials: "same-origin",
      cache: "no-store",
      headers,
    });
    if (!probe.ok) {
      const msg =
        probe.status === 401
          ? "登录态已失效，请重新登录后再下载"
          : probe.status === 403
            ? "无权限下载该导出文件"
            : probe.status === 404
              ? "导出任务不存在"
              : probe.status === 409
                ? "导出任务仍在处理中，请稍后刷新重试"
                : probe.status === 410
                  ? "导出文件已过期清理，请重新提交导出"
                  : "下载失败（HTTP " + probe.status + "）";
      toast(msg);
      return;
    }
  } catch {
    toast("无法发起下载，请检查网络后重试");
    return;
  }
  const a = el("a");
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
}
function exportTaskCell(key, value, item) {
  if (key === "status") return exportTaskState(item).label;
  // 优化（yxl-0.021-ha-rc.1）：download_url 列可下载时渲染高亮「下载」按钮，文件清理后渲染灰色「已过期」状态
  if (key === "download_url") {
    if (value) {
      const link = el("a", "export-download-link", "下载");
      link.href = String(value);
      link.download = item?.filename || `export-${item?.id || "logs"}.csv`;
      link.title = `下载 ${link.download}`;
      link.onclick = (e) => {
        e.preventDefault();
        e.stopPropagation();
        downloadExportTask(item);
      };
      link.onkeydown = (e) => {
        if (e.key === "Enter" || e.key === " ") e.stopPropagation();
      };
      return link;
    }
    if (exportTaskState(item).status === "complete") {
      const expired = el("span", "export-expired-badge", "已过期");
      expired.title = "文件下载后或超过 1 小时未下载已自动清理";
      return expired;
    }
    return "—";
  }
  return display(key, value);
}
async function generic(area, p) {
  const data = await request(p.url),
    actions = actionBar(p),
    key = p.items || "items";
  let rows = Array.isArray(data[key]) ? data[key] : null;
  if (rows && ["backups", "restores", "recall"].includes(p.id)) {
    const kind = {
      backups: "snapshot",
      restores: "restore",
      recall: "rehydrate",
    }[p.id];
    rows = rows.filter((row) => row.kind === kind);
  }
  const list = el("div"),
    find = el("input");
  find.placeholder = "筛选当前结果";
  find.setAttribute("aria-label", "筛选当前结果");
  const visibleRows = () => {
    const term = find.value.trim().toLowerCase();
    return (rows || []).filter((x) =>
      JSON.stringify(x).toLowerCase().includes(term),
    );
  };
  const refresh = () =>
    list.replaceChildren(
      table(
        visibleRows(), [], (item) => rowDetails(p, item),
        p.id === "exports" ? exportTaskCell : undefined,
      ),
    );
  find.oninput = refresh;
  const controls = append(
    el("div", "toolbar"),
    rows ? find : null,
    btn("下载 JSON", () =>
      jsonDownload(p.id + ".json", rows ? visibleRows() : data),
    ),
    actions,
  );
  if (p.id === "object-repos" && user.role === "admin" && user.scope === "all") {
    controls.append(btn("OSS 部署检查", async () => {
      const d = await request("/rd/flow/repositories?readiness=1");
      modal("OSS 部署检查", pairs({"允许清单":d.allowlist,"厂商端点配置数":d.vendor_profiles,
        "已配置凭据的授权前缀数":d.usable_destinations,"回环测试端点数":d.loopback_profiles}),
        note("此检查只检查部署文件。实际写入和回读的请求编号见对象副本校验结果。"));
    }));
  }
  const child = panel(p.title, controls, list);
  if (p.id === "exports")
    child.append(note("导出文件下载后约 3 分钟自动释放，未下载文件将在 1 小时后自动清理，避免占用服务器磁盘。"));
  if (p.id === "replicas" && !data.s3_configured)
    child.append(note("对象存储连接尚未配置。"));
  if (p.id === "policies")
    child.append(note("时间单位为分钟；保留数量为 0 时不按数量清理快照。"));
  if (p.id === "license")
    child.append(note(data.mode === "local"
      ? "YXL 使用本机公钥验证这份许可证。"
      : "此状态来自当前配置的独立研发授权服务。"));
  append(area, child);
  if (rows) refresh();
  else list.append(pairs(data));
}
function actionBar(p) {
  const box = el("span", "toolbar");
  for (const a of p.actions || [])
    if (!a.admin || user.role === "admin")
      box.append(btn(a.label, () => actionForm(a), "primary"));
  return box;
}
async function showPage(opts = {}) {
  if (!view) return;
  if (opts && opts.force) clearSwrCache();
  const id = location.pathname.startsWith("/view/")
    ? decodeURIComponent(location.pathname.slice(6))
    : "overview";
  current = pages.find((p) => p.id === id);
  if (!current) {
    current = pages.find((p) => p.kind === "dashboard") || pages[0];
    if (current) history.replaceState({}, "", uri(current));
  }
  if (!current) {
    view.replaceChildren(note("当前账号没有可访问的业务菜单"));
    return;
  }
  buildNav();
  document.getElementById("crumb").textContent = current.kind === "dashboard"
    ? "首页" : navigationSection(current) + " / " + menuTitle(current);
  view.dataset.page = current.id;
  document.title = current.title + " · ObsHub";
  const ns = ++ticket,
    area = el("div");
  view.replaceChildren(sectionHeading(current), area);
  area.append(pageSkeleton(current.kind));
  const staging = el("div");
  try {
    if (current.kind === "dashboard") await dashboard(staging, { force: !!opts?.force, isCurrent: () => ns === ticket, target: area });
    else await renderFeature(staging, current);
    if (ns === ticket && staging.childNodes.length) area.replaceChildren(...staging.childNodes);
  } catch (e) {
    if (ns !== ticket) return;
    if (e.status === 401) {
      clearSwrCache();
      user = null;
      return openLoginForCurrentPage();
    }
    area.replaceChildren(message(e.message), btn("重新读取", () => showPage({ force: true })));
  }
}
window.obshubNavigate = function (href) {
  if (!href || !href.startsWith("/view/")) return false;
  if (!view || !pages || !pages.length) return false;
  if (dialog && dialog.open) dialog.close();
  const basePath = href.split("?")[0];
  const nextUrl = href + (href.includes("?") ? "&" : "?") + "embed=1";
  const nextSearch = "?" + nextUrl.split("?")[1];
  // Re-render whenever path or query parameters change (including resetting back to bare /view/search)
  if (location.pathname !== basePath || location.search !== nextSearch) {
    history.pushState({}, "", nextUrl);
    showPage();
  }
  return true;
};
window.addEventListener("message", (ev) => {
  if (ev.origin !== location.origin || !ev.data || ev.data.type !== "obshub:navigate") return;
  window.obshubNavigate(ev.data.href);
});
function columnLabel(key) {
  return keyText[key] || key;
}
function typedField(f, preset) {
  const label = el("label", "field"),
    title = el("span", "", f.label || columnLabel(f.key));
  let input;
  const v = preset !== undefined && preset !== null ? preset : f.value;
  if (f.kind === "select") {
    input = el("select");
    for (const val of f.choices || []) {
      const option = el(
        "option",
        "",
        typeof val === "object" ? val.label : val,
      );
      option.value = typeof val === "object" ? val.value : val;
      input.append(option);
    }
    if (v != null) input.value = v;
  } else if (["json", "textarea"].includes(f.kind)) {
    input = el("textarea");
    input.value =
      v == null ? "" : typeof v === "string" ? v : JSON.stringify(v, null, 2);
    if (v == null && f.kind === "json") input.placeholder = "JSON";
  } else {
    input = el("input");
    input.type =
      {
        number: "number",
        decimal: "number",
        boolean: "checkbox",
        password: "password",
      }[f.kind] || "text";
    if (f.kind === "boolean") input.checked = !!v;
    else input.value = v ?? "";
    if (f.kind === "password") input.autocomplete = "new-password";
    if (f.kind === "decimal") input.step = "any";
  }
  input.name = f.key;
  append(label, title, input);
  return {
    node: label,
    read: () => {
      if (input.disabled) return undefined;
      if (f.kind === "boolean") return input.checked;
      const raw = input.value.trim();
      if (!raw) return undefined;
      if (["number", "decimal"].includes(f.kind)) {
        const value = Number(raw);
        if (
          !Number.isFinite(value) ||
          (f.kind === "number" && !Number.isInteger(value))
        )
          throw Error(f.label + " 需要有效数字");
        return value;
      }
      if (f.kind === "json") {
        try {
          return JSON.parse(raw);
        } catch {
          throw Error(f.label + " 需要有效 JSON");
        }
      }
      return f.kind === "password" ? input.value : raw;
    },
  };
}
function returnedFile(data) {
  if (!data.filename) return false;
  let b = null;
  if (typeof data.base64 === "string") {
    const bytes = Uint8Array.from(atob(data.base64), (c) => c.charCodeAt(0));
    b = new Blob([bytes], { type: "application/octet-stream" });
  } else if (typeof data.source === "string")
    b = new Blob([data.source], { type: "text/x-python;charset=utf-8" });
  else if (typeof data.csv === "string")
    b = new Blob(["\uFEFF", data.csv], { type: "text/csv;charset=utf-8" });
  else if (typeof data.text === "string")
    b = new Blob([data.text], { type: "text/plain;charset=utf-8" });
  if (!b) return false;
  download(data.filename, b);
  return true;
}
async function actionForm(a, presets = {}, scopedLinks) {
  if (a.path === roleProfilesPath + "/assign") return assignRoleProfiles();
  let mcpLinks;
  if (a.path === "/rd/mcp" && a.fields?.some(f => f.key === "object_id")) {
    const links = scopedLinks ?? (await request(a.path)).items;
    mcpLinks = links.filter(link => link.id && link.kind);
    if (!mcpLinks.length) throw Error("请先保存一个 MCP 连接");
    const choices = mcpLinks.map(link => ({
      value: link.id, label: `#${link.id} ${link.name}（${link.kind}）`,
    }));
    a = {...a, fields: a.fields.map(f => f.key === "id" ? {...f, kind: "select", choices} : f)};
  }
  if (a.path === "/rd/alert-rules" && a.fields?.some(f => f.key === "name")) {
    presets = { ...presets };
    for (const key of ["maintenance_start","maintenance_end"]) {
      if (typeof presets[key] === "number") {
        presets[key] = presets[key] ? new Date(presets[key] * 1000).toISOString() : "";
      }
    }
  }
  const form = el("form"),
    err = el("div"),
    inputs = (a.fields || []).map((f) => [f, typedField(f, presets[f.key])]);
  let packFile = null;
  if (a.path === "/rd/packs/import") {
    packFile = el("input");
    packFile.type = "file";
    packFile.accept = ".json,application/json";
    form.append(labeled("本地内容包 JSON 文件（优先于下方文本）", packFile));
  }
  const submit = el("button", "primary", a.label);
  submit.type = "submit";
  append(
    form,
    ...inputs.map((x) => x[1].node),
    err,
    append(
      el("div", "actions"),
      btn("取消", () => dialog.close()),
      submit,
    ),
  );
  if (mcpLinks) {
    const id = form.elements.namedItem("id");
    const key = form.elements.namedItem("key");
    const objectId = form.elements.namedItem("object_id");
    objectId.min = "1";
    objectId.max = "2147483647";
    function selectReadFields() {
      const s3 = mcpLinks.find(link => String(link.id) === id.value)?.kind === "s3";
      objectId.disabled = objectId.closest("label").hidden = !s3;
      objectId.required = s3;
      key.disabled = key.closest("label").hidden = s3;
    }
    id.onchange = selectReadFields;
    selectReadFields();
  }
  form.onsubmit = async (e) => {
    e.preventDefault();
    err.replaceChildren();
    submit.disabled = true;
    try {
      const body = {};
      for (const [f, c] of inputs) {
        if (f.key === "pack" && packFile?.files.length) {
          const file = packFile.files[0];
          if (file.size > 2 * 1024 * 1024) throw Error("所选文件超过服务允许的 2 MiB 请求大小");
          try {
            body.pack_text = new TextDecoder("utf-8", {fatal:true, ignoreBOM:true}).decode(await file.arrayBuffer());
            JSON.parse(body.pack_text);
          } catch {
            throw Error("无法读取内容包，请选择 UTF-8 编码的 JSON 文件");
          }
          continue;
        }
        const v = c.read();
        if (v !== undefined) body[f.key] = v;
      }
      let path = a.path.replace(/\{([\w]+)\}/g, (_, key) => {
        const value = body[key];
        if (value === undefined) throw Error("请填写 " + (keyText[key] || key));
        delete body[key];
        return encodeURIComponent(String(value));
      });
      if (path === "/rd/flow/query" && a.method === "POST") body.prepare_download = true;
      const method = (a.method || "POST").toUpperCase(),
        data = await request(
          method === "GET" ? queryURL(path, body) : path,
          method,
          body,
        );
      if (method !== "GET") await showPage();
      if (path === "/rd/packs/export") {
        jsonDownload("rd-content-pack-" + body.store_id + ".json", data);
        dialog.close();
        toast("内容包已导出");
        return;
      }
      if (returnedFile(data)) {
        dialog.close();
        toast("已下载 " + data.filename);
      } else if (a.path === "/rd/agent-setup" && data.command) {
        const command=el("textarea"); command.readOnly=true;command.rows=4;command.value=data.command;
        const controls=append(el("div","actions"),btn("复制命令",async()=>{
          await navigator.clipboard.writeText(data.command);toast("命令已复制");
        }));
        if(data.ca_certificate) controls.append(btn("下载采集 CA",()=>
          download("collector-ca.pem",new Blob([data.ca_certificate],{type:"application/x-pem-file"}))));
        const fingerprint=data.ca_sha256 ? note("CA SHA-256 · "+data.ca_sha256) : null;
        modal("采集端启动命令",note(data.preparation),labeled("启动命令",command),
          ...(fingerprint?[fingerprint]:[]),controls);
      } else if (data.api_key || data.token) {
        const result = append(
          el("div"),
          note("此凭据仅在本次操作后展示，请保存在受控位置。"),
          pairs(data),
        );
        modal(a.label + "结果", result);
      } else if (data.source === "elasticsearch" && Array.isArray(data.items))
        modal(a.label+"结果",dslResultView(data,body));
      else if (data.items && Array.isArray(data.items))
        modal(a.label, table(data.items));
      else if (data.ok && Object.keys(data).length === 1) {
        dialog.close();
        toast("已保存");
      } else
        modal(
          a.label + "结果",
          pairs(data),
          btn("下载结果 JSON", () => jsonDownload("result.json", data)),
        );
    } catch (ex) {
      err.append(message(ex.message));
    } finally {
      submit.disabled = false;
    }
  };
  modal(a.label, form);
}
function actionLink(p, label) {
  return (p.actions || []).find((a) => a.label === label);
}
function alertEvidenceSamples(evidence) {
  const samples = evidence?.samples || [];
  if (!samples.length) return note("该事件没有保留日志样本。");
  const searchPage = pageOfKind("search");
  const head = el("tr"), body = el("tbody");
  for (const label of ["事件编号", "时间", "级别", "样本摘要", "追踪 ID"])
    head.append(el("th", "", label));
  for (const sample of samples) {
    const source = el("td");
    if (searchPage && evidence.rule?.store_id && sample.id) {
      const link = el("a", "", "查看原文 #" + sample.id);
      link.href = queryURL(uri(searchPage), {
        store_id: evidence.rule.store_id, query_string: "id=" + sample.id,
      });
      source.append(link);
    } else {
      source.textContent = pretty(sample.id);
    }
    const row = append(el("tr"), source);
    if (searchPage && sample.id) {
      row.className = "selectable";
      row.tabIndex = 0;
      row.setAttribute("aria-label", "查看记录 " + sample.id);
      row.onclick = e => {
        if (!e.target.closest("a")) eventDetails(sample).catch(showError);
      };
      row.onkeydown = e => {
        if (e.key === "Enter" && e.target === row) eventDetails(sample).catch(showError);
      };
    }
    for (const key of ["ts", "level", "message", "trace_id"])
      row.append(el("td", "", display(key, sample[key])));
    body.append(row);
  }
  return append(el("div", "tablebox"), append(el("table"), append(el("thead"), head), body));
}
function restoreEsSnapshot(snapshot, jobsPage) {
  const [label, name] = field("新日志库名称");
  name.required = true;
  name.maxLength = 96;
  const submit = el("button", "primary", "提交恢复");
  submit.type = "submit";
  const form = append(
    el("form", "stack"),
    pairs({ snapshot: snapshot.name, source_store: snapshot.sid }),
    note("恢复会创建新日志库。请填写尚未使用的名称。"),
    label,
    append(el("div", "actions"), btn("取消", () => dialog.close()), submit),
  );
  form.onsubmit = async (event) => {
    event.preventDefault();
    const target = name.value.trim();
    if (submit.disabled) return;
    if (!target) return showError(Error("请输入新日志库名称"));
    submit.disabled = true;
    try {
      const task = await request(jobsPage.url, "POST", { snapshot: snapshot.name, name: target });
      dialog.close();
      toast("恢复任务 #" + task.id + " 已提交");
      navigate(jobsPage);
    } catch (error) {
      showError(error);
    } finally {
      submit.disabled = false;
    }
  };
  modal("将索引快照恢复到新库", form);
}

const esRestoreLabels = new Map([
  ["queued", "排队中"],
  ["restoring", "恢复中"],
  ["cleanup", "待清理临时索引"],
  ["succeeded", "新库已恢复 · 索引转存待核对"],
  ["failed", "失败"],
]);
function esRestoreCell(key, value) {
  if (key === "state") return esRestoreLabels.get(value) ?? "状态未知";
  if (key === "created" || key === "updated") return timestamp(value);
  return display(key, value);
}
function esRestoreDetails(job) {
  const parts = [pairs({
    编号: job.id,
    快照: job.snapshot,
    "来源日志库 ID": job.source_store,
    目标日志库: job.name,
    "目标日志库 ID": job.target_store,
    状态: esRestoreCell("state", job.state),
    日志条数: job.rows_count,
    提交时间: timestamp(job.created),
    更新时间: timestamp(job.updated),
    ...(job.error ? { 失败原因: job.error } : {}),
  })];
  if (job.state === "succeeded" && job.target_store != null) {
    parts.push(note("日志已恢复到本地新库。Kafka 和 Elasticsearch 的异步转存进度需要单独核对。"));
    const actions = el("div", "toolbar");
    const search = pageOfKind("search"), flow = pages.find((page) => page.id === "flow");
    if (search) actions.append(btn("查看新库日志", () => {
      dialog.close();
      history.pushState({}, "", queryURL(uri(search), { store_id: job.target_store }));
      return showPage();
    }));
    if (flow) actions.append(btn("核对索引转存", async () => {
      const status = await request(queryURL(flow.url, { store_id: job.target_store }));
      const [progress] = status.items || [];
      modal("索引转存", pairs({
        "目标日志库 ID": job.target_store,
        转存: status.enabled ? "已启用" : "已停用",
        待发布: progress?.unpublished,
        待索引: progress?.awaiting_index,
        已索引操作: progress?.indexed_operations,
      }));
    }));
    if (actions.childElementCount) parts.push(actions);
  }
  modal("ES 恢复任务详情", ...parts);
}
async function esRestoresPage(area, page) {
  const { items } = await request(page.url);
  area.append(panel(page.title, table(
    items || [],
    ["id", "snapshot", "source_store", "name", "state", "target_store", "rows_count"],
    esRestoreDetails,
    esRestoreCell,
  )));
}
const evidenceModules = new Map([
  ["backup", "备份审计"],
  ["alerts", "告警历史"],
  ["exports", "导出任务"],
  ["platform", "平台审计"],
]);
const evidencePackStates = new Map([
  ["pending", "生成中"],
  ["done", "已完成"],
  ["failed", "失败"],
]);
function evidencePackState(status) {
  return evidencePackStates.get(status) ?? "状态未知";
}
function evidencePackBytes(size) {
  return size == null ? "—" : digits.format(size) + " B";
}
async function createEvidencePack(page) {
  const stores = (await request("/rd/stores")).items || [];
  const [titleLabel, title] = field("标题（可留空）");
  const [fromLabel, from] = field("开始时间（本地时间）", "datetime-local");
  const [toLabel, to] = field("结束时间（本地时间）", "datetime-local");
  const [incidentLabel, incident] = field("告警编号（可留空）", "number");
  const store = select(stores.map((item) => ({ name: item.name, value: item.id })), "所有可见日志库");
  const end = new Date();
  from.value = localDateInput(new Date(end.getTime() - 7 * 86400000));
  to.value = localDateInput(end);
  for (const date of [from, to]) {
    date.required = true;
    date.step = "any";
  }
  incident.min = "1";
  incident.step = "1";
  const modules = el("fieldset", "role-options");
  modules.append(el("legend", "", "证据模块"));
  const options = [...evidenceModules].map(([value, label]) => {
    const input = el("input");
    input.type = "checkbox";
    modules.append(append(el("label", "role-check"), input, el("span", "", label)));
    return { value, input };
  });
  const submit = el("button", "primary", "提交生成");
  submit.type = "submit";
  const form = append(
    el("form", "stack"),
    titleLabel, fromLabel, toLabel, labeled("日志库（可留空）", store), incidentLabel,
    modules,
    note("结束时间不计入范围。未选模块时默认收集全部；指定告警后仅收集告警模块。"),
    append(el("div", "actions"), btn("取消", () => dialog.close()), submit),
  );
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    try {
      const startDate = new Date(from.value), endDate = new Date(to.value);
      if (!(startDate < endDate)) throw Error("开始时间应早于结束时间");
      const selected = options.filter(({ input }) => input.checked).map(({ value }) => value);
      const incidentId = incident.value ? Number(incident.value) : null;
      if (incidentId != null && (!Number.isSafeInteger(incidentId) || incidentId < 1))
        throw Error("请输入有效的告警编号");
      if (incidentId != null && selected.some((value) => value !== "alerts"))
        throw Error("请清除其他模块，或仅选择告警历史");
      const label = title.value.trim();
      if ([...label].length > 200) throw Error("标题最多可输入 200 个字符");
      const body = { from: startDate.toISOString(), to: endDate.toISOString() };
      if (label) body.title = label;
      if (store.value) body.store_id = Number(store.value);
      if (selected.length) body.modules = selected;
      if (incidentId != null) body.incident_id = incidentId;
      const item = await request(page.url, "POST", body);
      dialog.close();
      toast("证据包 #" + item.id + " 已提交");
      navigate(page);
    } catch (error) {
      showError(error);
    } finally {
      submit.disabled = false;
    }
  };
  modal("生成合规证据包", form);
}
async function downloadEvidencePack(path, id) {
  const url = new URL(path + "/" + encodeURIComponent(id) + "/download", location.origin);
  const result = await fetch(url, {
    mode: "same-origin", credentials: "same-origin", cache: "no-store",
    headers: { Accept: "application/zip" },
  });
  if (!result.ok) {
    const error = await result.json().catch(() => null);
    throw Error(error?.error || "下载失败（HTTP " + result.status + "）");
  }
  if (result.headers.get("Content-Type")?.split(";")[0].trim() !== "application/zip")
    throw Error("服务未返回证据 ZIP 文件");
  const name = result.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/i)?.[1]
    ?? "rd-evidence-pack-" + id + ".zip";
  download(name, await result.blob());
}
function deleteEvidencePack(page, item) {
  const confirm = btn("确认删除", async () => {
    confirm.disabled = true;
    try {
      await request(page.url + "/" + encodeURIComponent(item.id), "DELETE", {});
      dialog.close();
      toast("证据包已删除");
      await showPage();
    } finally {
      confirm.disabled = false;
    }
  }, "primary");
  modal(
    "删除证据包",
    note("确认删除「" + (item.title || "#" + item.id) + "」的证据包？"),
    append(el("div", "actions"), btn("取消", () => dialog.close()), confirm),
  );
}
async function evidencePacksPage(area, page) {
  const before = new URLSearchParams(location.search).get("before");
  const path = queryURL(page.url, { before });
  const initial = await request(path);
  const legacyAudit = page.actions?.find((action) => action.path === "/rd/vault/audit");
  const immediate = page.actions?.find((action) => action.path === "/rd/vault/evidence");
  const controls = append(
    el("div", "toolbar"),
    btn("生成证据包", () => createEvidencePack(page), "primary"),
    legacyAudit ? btn(legacyAudit.label, async () => {
      const audit = await request(legacyAudit.path);
      modal(legacyAudit.label, table(audit.items || []));
    }) : null,
    immediate ? btn(immediate.label, () => actionForm(immediate)) : null,
  );
  const progress = note(""), list = el("div");
  function render({ items, next_before: nextBefore }) {
    const rows = items || [];
    const grid = opGrid(rows, [
      ["编号", (item) => item.id],
      ["标题", (item) => item.title],
      ["状态", (item) => evidencePackState(item.status)],
      ["提交时间", (item) => timestamp(item.created)],
      ["文件大小", (item) => evidencePackBytes(item.size_bytes)],
    ], (item) => [
      item.status === "done" ? btn("下载 ZIP", () => downloadEvidencePack(page.url, item.id)) : null,
      btn("删除", () => deleteEvidencePack(page, item)),
    ], (item) => modal("证据包详情", pairs({
      编号: item.id,
      标题: item.title,
      状态: evidencePackState(item.status),
      提交时间: timestamp(item.created),
      完成时间: timestamp(item.finished),
      开始时间: item.from,
      结束时间: item.to,
      "日志库 ID": item.store_id,
      告警编号: item.incident_id,
      模块: item.modules?.map((value) => evidenceModules.get(value) || value).join("、")
        || (item.incident_id == null ? "全部" : evidenceModules.get("alerts")),
      文件大小: evidencePackBytes(item.size_bytes),
      "SHA-256": item.sha256,
      ...(item.error ? { 失败原因: item.error } : {}),
    })));
    const pager = append(
      el("div", "toolbar"),
      before ? btn("返回最新", () => navigate(page)) : null,
      nextBefore ? btn("查看较早记录", () => {
        history.pushState({}, "", queryURL(uri(page), { before: nextBefore }));
        return showPage();
      }) : null,
    );
    const pending = rows.some((item) => item.status === "pending");
    progress.hidden = !pending;
    progress.textContent = pending ? "正在生成的证据包会自动更新。" : "";
    list.replaceChildren(grid, pager);
    return pending;
  }
  const interacting = () => dialog.open || list.contains(document.activeElement);
  function poll() {
    setTimeout(async () => {
      if (!list.isConnected) return;
      if (interacting()) {
        poll();
        return;
      }
      try {
        const data = await request(path);
        if (list.isConnected && (interacting() || render(data))) poll();
      } catch {
        if (list.isConnected)
          progress.textContent = "暂时无法自动刷新。可用页面右上角的刷新重试。";
      }
    }, 2000);
  }
  area.append(panel(page.title, controls, progress, list));
  if (render(initial)) poll();
}
async function rowDetails(p, item) {
  const controls = el("div", "toolbar");
  if (p.id === "es-snapshots" && user.role === "admin" && item.state === "SUCCESS") {
    const jobsPage = pages.find((page) => page.id === "es-restores");
    if (jobsPage) controls.append(btn("恢复到新库", () => restoreEsSnapshot(item, jobsPage)));
  }
  if (
    p.id === "online" && user.role === "admin" && user.scope === "all" &&
    item.username && item.username !== user.username
  ) {
    controls.append(btn("撤销此账号的会话", () => {
      const confirm = btn("确认撤销", async () => {
        confirm.disabled = true;
        try {
          const { revoked } = await request(p.url, "POST", { username: item.username });
          dialog.close();
          await showPage();
          toast(revoked ? "已撤销 " + digits.format(revoked) + " 个会话" : "该账号已无有效会话");
        } finally {
          confirm.disabled = false;
        }
      }, "primary");
      modal(
        "撤销登录会话",
        note("撤销后，「" + item.username + "」的所有现有会话将结束，需要重新登录。"),
        append(el("div", "actions"), btn("取消", () => dialog.close()), confirm),
      );
    }));
  }
  if (["deliveries","agent-alerts"].includes(p.id) && (item.kind || item.channel)==="aliyun-sms" && item.receipt?.biz_id && user.role==="admin") {
    controls.append(btn("查询运营商回执",async()=>{
      const receipt=await request(p.url,"POST",{action:"refresh_sms_receipt",delivery_id:item.delivery_id || item.id});
      modal("短信回执",note(receiptLabel({...item,receipt})),pairs(receipt));
      await showPage();
    }));
  }
  if(p.id==="tasks") controls.append(btn("匹配与采集进度",async()=>{
      const d=await request(queryURL("/rd/task-diagnostics",{id:item.id}));
      modal("任务采集诊断",table(d.items||[],["agent_id","path","status","offset_start","offset_end","unread_bytes","read_bytes_per_second","last_seen"]));}));
  if (p.id === "incidents") {
    controls.append(
      btn("证据与时间线", async () => {
        const d = await request(
          queryURL("/rd/incident-evidence", { id: item.id }),
        );
        const {samples, ...summary} = d.evidence || { 状态: "无存档证据" };
        modal(
          "告警证据",
          pairs(summary),
          panel("关联日志", alertEvidenceSamples(d.evidence)),
          panel("处置时间线", table(d.timeline || [])),
          panel("告警联动执行", table(d.automation || [], ["skill","status","elapsed_ms","diagnosis","run_id"])),
        );
      }),
    );
    const ai = pageOfKind("chat");
    if (ai)
      controls.append(
        btn("用 AI 分析证据", () => {
          dialog.close();
          history.pushState(
            {},
            "",
            uri(ai) + "?mode=incident&id=" + encodeURIComponent(item.id),
          );
          showPage();
        }),
      );
  }
  if (p.id === "boards")
    controls.append(
      btn("运行看板", async () => {
        const data = await request("/rd/boards/" + encodeURIComponent(item.id));
        modal(item.name || "聚合结果", data.panels ? savedBoardView(data) : aggregationView(data));
      }),
    );
  if (p.id === "agents") {
    const dest = pages.find((x) => x.kind === "agent");
    if (dest)
      controls.append(
        btn("查看主机指标", () => {
          dialog.close();
          history.pushState(
            {},
            "",
            uri(dest) + "?agent_id=" + encodeURIComponent(item.id),
          );
          showPage();
        }),
      );
  }
  if (["backups","restores"].includes(p.id) && item.id)
    controls.append(btn("查看任务轨迹", async () => {
      const result = await request("/rd/vault/jobs/" + encodeURIComponent(item.id));
      modal("任务轨迹", pairs(result.job || result), table(result.timeline || result.events || []));
    }));
  if (p.id === "drills" && item.job_id)
    controls.append(
      btn("下载演练报告", async () => {
        const d = await request(
          "/rd/vault/drills/" + encodeURIComponent(item.job_id) + "/report",
        );
        returnedFile(d);
      }),
    );
  if (p.id === "saved")
    controls.append(
      btn("执行已存检索", async () => {
        const d = await request(
          "/rd/saved-searches/" + encodeURIComponent(item.id),
        );
        modal(
          item.name || "搜索结果",
          table(
            d.items || [],
            ["ts", "store_name", "level", "message"],
            eventDetails,
          ),
        );
      }),
    );
  if (p.id === "incidents")
    controls.append(
      btn("处置历史", async () => {
        const d = await request(
          queryURL("/rd/incident-history", { id: item.id }),
        );
        modal("处置历史", table(d.items));
      }),
    );
  for (const a of p.actions || [])
    if (
      (!a.admin || user.role === "admin") &&
      (a.fields || []).some((f) => f.key === "id" || f.key === "snapshot_id")
    )
      controls.append(
        btn(a.label, () =>
          actionForm(a, { ...item, snapshot_id: item.snapshot_id || item.id }),
        ),
      );
  let details = item;
  if (p.id === "exports") {
    const { status, label } = exportTaskState(item);
    details = { ...item, status: label };
    if (status === "complete") {
      if (item.download_url) {
        controls.append(btn("下载文件", () => downloadExportTask(item), "primary"));
      } else {
        controls.append(note("该导出文件已过期或下载后已自动清理，如需文件请重新提交导出。"));
      }
    } else if (status === "queued" || status === "running") {
      controls.append(
        note(status === "running" ? `任务正在导出中（当前已处理 ${num(item.row_count || 0)} 条），刷新查看最新进度。` : "任务正在后台排队，刷新后查看进度。"),
        btn("刷新任务列表", () => {
          dialog.close();
          return showPage();
        }),
      );
    } else if (status === "failed") {
      controls.append(note("请查看失败原因，调整查询或确认权限后重新提交。"));
    }
  }
  modal(p.title + "详情", controls, pairs(details));
}
function select(items, placeholder) {
  const node = el("select");
  if (placeholder != null) {
    const opt = el("option", "", placeholder);
    opt.value = "";
    node.append(opt);
  }
  for (const item of items) {
    const opt = el("option", "", String(item.name));
    opt.value = String(item.value);
    node.append(opt);
  }
  return node;
}
function labeled(title, node) {
  node.setAttribute("aria-label",title);
  return append(el("label", "field"), el("span", "", title), node);
}
function lqField(title, node, badge = "") {
  const label = el("label", "field lq-field");
  const head = el("span", "lq-field-head");
  head.append(document.createTextNode(title));
  if (badge) head.append(el("span", "lq-default-badge", badge));
  label.append(head, node);
  node.setAttribute("aria-label", title);
  return label;
}
function num(n) {
  return digits.format(Number(n) || 0);
}
function pageOfKind(k) {
  return pages.find((p) => p.kind === k);
}
// v0.4.5: 日志详情抽屉 L0 会话级缓存（同指纹重复点击 0ms 命中，零后端请求）
const logExplainClientCache = new Map();
const LOG_EXPLAIN_CACHE_MAX = 200;

// v0.4.5: 前端轻量指纹归一化（去除时间戳/线程号/易变 ID，保留异常主行与 CODE/DESC）
function logClientExplainKey(event, mode) {
  const f = event.fields || {};
  const env = String(f.env || "").trim().toLowerCase();
  const svc = String(f.service_name || f.service || event.store_name || "").trim().toLowerCase();
  const lvl = String(event.level || "").trim().toUpperCase();
  const lines = String(event.message || "")
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
  let head = (lines[0] || "")
    .replace(/^\d{4}[-/]\d{2}[-/]\d{2}[T\s]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\s*/, "")
    .replace(/^(?:TRACE|DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL)\b\s*/i, "");
  for (let i = 0; i < 3; i++) {
    const next = head.replace(/^\s*\[[^\]]{1,80}\]\s*/, "");
    if (next === head) break;
    head = next;
  }
  const exc =
    lines
      .slice(1, 15)
      .find((ln) => /(?:Exception|Error|Throwable|Caused by:|CODE:\s*\d+|DESC:|panic:|Traceback)/i.test(ln) && !ln.startsWith("at ")) || "";
  const norm = (head.slice(0, 180) + "|" + exc.slice(0, 200))
    .replace(/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, "<uuid>")
    .replace(/\b(?:0x)?[0-9a-f]{8,}\b/gi, "<hex>")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
  return [mode, env, svc, lvl, norm].join("||");
}

function tryFormatJsonMessage(text) {
  const raw = String(text || "").trim();
  if (!raw || (raw[0] !== "{" && raw[0] !== "[")) return null;
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object") {
      return JSON.stringify(parsed, null, 2);
    }
  } catch {
    return null;
  }
  return null;
}

function isStackTraceText(text) {
  const raw = String(text || "");
  if (!raw.includes("\n")) return false;
  return /(?:^\s*at\s+[\w.$<>]+\(|^\s*Caused by:|^\s*Traceback \(most recent call last\):|^\s*File ".*", line \d+)/m.test(raw);
}

function isFrameworkStackLine(line) {
  return /^\s*at\s+(?:java\.|javax\.|jakarta\.|sun\.|jdk\.|org\.springframework\.|org\.apache\.|io\.netty\.|reactor\.|kotlin\.|scala\.|com\.sun\.|org\.eclipse\.|org\.hibernate\.|com\.fasterxml\.|ch\.qos\.logback\.|org\.slf4j\.)/.test(
    line,
  );
}

// v0.4.5: 纯前端堆栈高亮与第三方框架帧折叠（零后端开销）
function renderStackMessage(preEl, text, collapseFrameworks) {
  preEl.replaceChildren();
  const lines = String(text || "").split(/\r?\n/);
  const frag = document.createDocumentFragment();
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const isFw = isFrameworkStackLine(line);
    if (collapseFrameworks && isFw) {
      const start = i;
      while (i < lines.length && isFrameworkStackLine(lines[i])) i++;
      const count = i - start;
      if (count > 3) {
        // Show first 2 framework frames for context, fold the remaining consecutive frames
        for (let k = start; k < start + 2; k++) {
          frag.append(el("span", "ld-ln ld-ln-fw", lines[k] + "\n"));
        }
        const hiddenLines = lines.slice(start + 2, i);
        const hiddenWrap = el("span", "ld-fw-hidden");
        for (const hl of hiddenLines) {
          hiddenWrap.append(el("span", "ld-ln ld-ln-fw", hl + "\n"));
        }
        const toggle = el("button", "ld-fw-toggle", "⋯ 展开已折叠的 " + hiddenLines.length + " 行框架堆栈");
        toggle.type = "button";
        toggle.onclick = () => {
          const opened = hiddenWrap.classList.toggle("is-open");
          toggle.textContent = opened
            ? "⌃ 收起 " + hiddenLines.length + " 行框架堆栈"
            : "⋯ 展开已折叠的 " + hiddenLines.length + " 行框架堆栈";
        };
        frag.append(toggle, document.createTextNode("\n"), hiddenWrap);
        continue;
      }
      for (let k = start; k < i; k++) {
        frag.append(el("span", "ld-ln ld-ln-fw", lines[k] + (k < lines.length - 1 ? "\n" : "")));
      }
      continue;
    }

    let cls = "ld-ln";
    if (isFw) {
      cls += " ld-ln-fw";
    } else if (/^\s*at\s+[\w.$<>]+\(/.test(line) || /^\s*File ".*", line \d+/.test(line)) {
      cls += " ld-ln-biz";
    } else if (
      i === 0 ||
      /(?:Caused by:|Exception\b|Error\b|Throwable\b|CODE:\s*\d+|DESC:|panic:|FATAL\b)/i.test(line)
    ) {
      cls += " ld-ln-exc";
    }
    frag.append(el("span", cls, line + (i < lines.length - 1 ? "\n" : "")));
    i++;
  }
  preEl.append(frag);
}

function buildLogMetaBar(event) {
  const f = event.fields || {};
  const bar = el("div", "ld-meta-bar");
  const lvl = String(event.level || "—").toUpperCase();
  bar.append(el("span", "lq-level lq-level-" + lvl.toLowerCase(), lvl));

  const addChip = (label, value, copyable = false) => {
    if (value === null || value === undefined || value === "") return;
    const text = String(value);
    const chip = el("span", "ld-chip" + (copyable ? " is-copyable" : ""));
    chip.append(el("span", "ld-chip-k", label), el("span", "ld-chip-v", text));
    chip.title = copyable ? "点击复制 " + label + "：" + text : label + ": " + text;
    if (copyable) {
      chip.onclick = () => copyText(text).then(() => toast("已复制 " + label));
    }
    bar.append(chip);
  };

  addChip("时间", timestamp(event.ts, true));
  addChip("环境", f.env);
  addChip("服务", f.service_name || f.service);
  addChip("主机", f.server_name || f.host);
  addChip("日志库", event.store_name || (event.store_id != null ? "#" + event.store_id : ""));
  addChip("trace_id", event.trace_id, true);
  return bar;
}

function buildLogFieldsSection(event) {
  const section = el("section", "ld-fields-section");
  const head = el("div", "ld-sec-head");
  head.append(el("h3", "", "结构化字段与元信息"));
  section.append(head);

  const dl = el("dl", "pairs ld-fields-pairs");
  const skip = new Set(["message", "fields"]);
  const rows = [];
  for (const [k, v] of Object.entries(event || {})) {
    if (skip.has(k)) continue;
    if (k === "trace_id" && v === event.receipt_id && "accepted" in event) continue;
    rows.push([keyText[k] || k, k, v]);
  }
  const fieldsObj = event && event.fields && typeof event.fields === "object" ? event.fields : {};
  for (const [fk, fv] of Object.entries(fieldsObj)) {
    rows.push(["fields." + fk, "fields." + fk, fv]);
  }

  for (const [label, rawKey, val] of rows) {
    const dd = el("dd");
    if (val && typeof val === "object") {
      dd.append(el("pre", "", JSON.stringify(val, null, 2)));
    } else {
      const str = display(rawKey, val);
      dd.textContent = str;
      if (str && str !== "—") {
        dd.classList.add("is-copyable");
        dd.title = "点击复制：" + str;
        dd.onclick = () => copyText(str).then(() => toast("已复制 " + label));
      }
    }
    append(dl, el("dt", "", label), dd);
  }
  section.append(dl);
  return section;
}

// v0.4.6: 校验是否为合法 OTel 16/32 位十六进制 TraceID（排除业务 36 位带连字符 UUID，避免跳 Jaeger 报 400）
function isValidOtelTraceId(id) {
  const s = String(id || "").trim();
  return /^[0-9a-f]{16}(?:[0-9a-f]{16})?$/i.test(s) && !/^0+$/.test(s);
}

const LOGBACK_OTEL_SNIPPET =
  "%d{yyyy-MM-dd HH:mm:ss.SSS} %-5level [%thread] [trace_id=%X{trace_id:-} span_id=%X{span_id:-}] %logger{36} - %msg%n";

function renderExplainResultToPanel(aiPanel, data, mode, onRetry) {
  aiPanel.hidden = false;
  aiPanel.replaceChildren();
  aiPanel.classList.toggle("is-translate-mode", mode === "translate");

  const header = el("div", "ld-ai-head");
  const left = el("div", "ld-ai-title-wrap");
  if (mode === "translate") {
    left.append(
      el(
        "span",
        "ld-ai-badge " + (data.llm_used ? "is-llm" : "is-rule"),
        data.llm_used ? "译 中文翻译" + (data.llm_model ? " · " + data.llm_model : "") : "译 本地规则翻译",
      ),
    );
  } else {
    left.append(
      el(
        "span",
        "ld-ai-badge " + (data.llm_used ? "is-llm" : "is-rule"),
        data.llm_used ? "✨ SRE 深度排查" + (data.llm_model ? " · " + data.llm_model : "") : "本地规则降级排查",
      ),
    );
    if (data.fault_category) {
      left.append(el("span", "ld-ai-badge is-cat", data.fault_category));
    }
  }
  if (!data.llm_used && data.degrade_reason) {
    const reasonLabel = {
      no_llm_configured: "未配置大模型",
      degraded_timeout: "大模型超时已降级",
      degraded_busy: "并发限流已降级",
      degraded_error: "大模型响应异常已降级",
    }[data.degrade_reason] || data.degrade_reason;
    left.append(el("span", "ld-ai-meta-tag is-warn", reasonLabel));
  }
  if (data.cached) {
    const layerMap = { client: "本地缓存", memory: "内存缓存", db: "指纹缓存", inflight: "并发复用" };
    left.append(el("span", "ld-ai-meta-tag", "⚡ " + (layerMap[data.cache_layer] || "已命中缓存")));
  }
  if (typeof data.latency_ms === "number") {
    left.append(el("span", "ld-ai-meta-tag", data.latency_ms + " ms"));
  }
  if (data.redaction_count > 0) {
    left.append(el("span", "ld-ai-meta-tag", "已脱敏 " + data.redaction_count + " 处"));
  }

  const actions = el("div", "ld-ai-actions");
  const retryBtn = btn("刷新", () => onRetry(mode, true), "ld-mini-btn");
  const hideBtn = btn("收起", () => { aiPanel.hidden = true; }, "ld-mini-btn");
  actions.append(retryBtn, hideBtn);
  header.append(left, actions);
  aiPanel.append(header);

  if (data.env_mismatch_hint) {
    aiPanel.append(el("div", "ld-ai-alert", "⚠️ " + data.env_mismatch_hint));
  }

  // Mode 1: Fast Chinese Translation (concise meaning + key_fields breakdown ONLY)
  if (mode === "translate") {
    if (data.translation) {
      const blk = el("div", "ld-ai-block");
      blk.append(el("div", "ld-ai-text ld-ai-translation", data.translation));
      aiPanel.append(blk);
    }
    if (Array.isArray(data.key_fields) && data.key_fields.length) {
      const grid = el("div", "ld-kf-grid");
      for (const kf of data.key_fields) {
        const chip = el("div", "ld-kf-item");
        chip.append(el("code", "ld-kf-k", kf.field || ""), el("span", "ld-kf-v", kf.meaning || ""));
        grid.append(chip);
      }
      aiPanel.append(grid);
    }
    return;
  }

  // Mode 2: Ultra-crisp <=200-char SRE Troubleshooting Card (Cause / Action / Root Fix + Impact)
  if (Array.isArray(data.evidence_badges) && data.evidence_badges.length) {
    const evBar = el("div", "ld-ev-badges");
    for (const b of data.evidence_badges) {
      evBar.append(el("span", "ld-ev-tag", b));
    }
    aiPanel.append(evBar);
  }

  const summaryText = data.summary || (Array.isArray(data.probable_causes) && data.probable_causes[0]) || "";
  if (summaryText) {
    const row = el("div", "ld-crisp-row");
    row.append(el("span", "ld-crisp-k", "原因"), el("div", "ld-crisp-v is-strong", summaryText));
    aiPanel.append(row);
  }

  const immediate = Array.isArray(data.immediate_actions) && data.immediate_actions.length
    ? data.immediate_actions
    : (data.check_steps || []);
  if (immediate.length) {
    const row = el("div", "ld-crisp-row");
    const box = el("div", "ld-crisp-v");
    if (immediate.length === 1) {
      box.textContent = immediate[0];
    } else {
      const ol = el("ol", "ld-ai-list ld-ai-compact");
      for (const s of immediate.slice(0, 2)) ol.append(el("li", "", s));
      box.append(ol);
    }
    row.append(el("span", "ld-crisp-k", "排查"), box);
    aiPanel.append(row);
  }

  if (Array.isArray(data.long_term_fixes) && data.long_term_fixes.length) {
    const row = el("div", "ld-crisp-row");
    const box = el("div", "ld-crisp-v");
    if (data.long_term_fixes.length === 1) {
      box.textContent = data.long_term_fixes[0];
    } else {
      const ol = el("ol", "ld-ai-list ld-ai-compact");
      for (const f of data.long_term_fixes.slice(0, 2)) ol.append(el("li", "", f));
      box.append(ol);
    }
    row.append(el("span", "ld-crisp-k", "根治"), box);
    aiPanel.append(row);
  }

  if (data.expected_impact) {
    aiPanel.append(el("div", "ld-ai-impact", "📈 收益：" + data.expected_impact));
  }
}

async function eventDetails(item, opts = {}) {
  // v0.4.5: 列表项已含完整正文与结构化字段时直接本地秒开抽屉，避免冗余 /rd/search/<id> 点查压力
  const hasFullPayload =
    item &&
    typeof item.message === "string" &&
    item.fields &&
    typeof item.fields === "object" &&
    Boolean(item.ts);
  let event = item;
  if (!hasFullPayload && item && item.id != null) {
    const d = await request("/rd/search/" + encodeURIComponent(item.id));
    event = d.item || item;
  }

  const tools = el("div", "toolbar ld-toolbar");
  const aiPanel = el("section", "ld-ai-card");
  aiPanel.hidden = true;
  let explainBusy = false;

  const runExplain = async (mode = "diagnose", forceRefresh = false) => {
    if (explainBusy) return;
    const rawMessage = String(event.message || "").trim();
    if (!rawMessage) {
      toast("该日志正文为空");
      return;
    }
    const clientKey = "v3||" + logClientExplainKey(event, mode);
    if (!forceRefresh && logExplainClientCache.has(clientKey)) {
      const cached = { ...logExplainClientCache.get(clientKey), cached: true, cache_layer: "client", latency_ms: 0 };
      renderExplainResultToPanel(aiPanel, cached, mode, runExplain);
      return;
    }

    explainBusy = true;
    aiPanel.hidden = false;
    const stages =
      mode === "translate"
        ? ["AI 翻译中…", "AI 翻译中，正在整理关键字段…"]
        : [
            "AI 排查中，正在分析日志与关联上下文…",
            "AI 排查中，正在定位根因与排查步骤…",
            "AI 排查中，正在生成优化建议（首次分析后自动缓存）…",
          ];
    const startMs = Date.now();
    const loadingBox = el("div", "ld-ai-loading-box");
    const loadingRow = el("div", "ld-ai-loading");
    const spinner = el("span", "ld-ai-spinner");
    const textNode = el("span", "ld-ai-loading-txt", stages[0]);
    const timerNode = el("span", "ld-ai-loading-sec", "0s");
    loadingRow.append(spinner, textNode, timerNode);
    const skel = append(el("div", "ld-ai-skel"), el("i"), el("i"));
    loadingBox.append(loadingRow, skel);
    aiPanel.replaceChildren(loadingBox);
    const tick = setInterval(() => {
      const sec = Math.floor((Date.now() - startMs) / 1000);
      timerNode.textContent = sec + "s";
      const idx = sec >= 8 ? Math.min(2, stages.length - 1) : sec >= 3 ? Math.min(1, stages.length - 1) : 0;
      textNode.textContent = stages[idx];
    }, 500);

    try {
      const f = event.fields || {};
      const data = await request("/rd/ai/log-explain", "POST", {
        mode,
        force_refresh: forceRefresh,
        message: rawMessage,
        level: event.level || "",
        store_name: event.store_name || "",
        ts: event.ts || "",
        trace_id: event.trace_id || "",
        env: f.env || "",
        service: f.service_name || f.service || "",
        host: f.server_name || f.host || "",
        fields: f,
      });
      if (logExplainClientCache.size >= LOG_EXPLAIN_CACHE_MAX) {
        const firstKey = logExplainClientCache.keys().next().value;
        if (firstKey !== undefined) logExplainClientCache.delete(firstKey);
      }
      logExplainClientCache.set(clientKey, data);
      renderExplainResultToPanel(aiPanel, data, mode, runExplain);
    } catch (err) {
      aiPanel.replaceChildren(
        el("div", "ld-ai-error", "解读失败：" + (err && err.message ? err.message : String(err))),
      );
    } finally {
      clearInterval(tick);
      explainBusy = false;
    }
  };

  const diagBtn = btn("✨ AI 深度排查", () => runExplain("diagnose", false), "ld-btn-ai");
  const transBtn = btn("译 中文翻译", () => runExplain("translate", false), "ld-btn-trans");
  tools.append(diagBtn, transBtn);

  const ai = pageOfKind("chat");
  if (ai)
    tools.append(
      btn("深度追问", () => {
        dialog.close();
        history.pushState(
          {},
          "",
          uri(ai) + "?mode=event&id=" + encodeURIComponent(event.id),
        );
        showPage();
      }),
    );
  const openWaterfall = (id) => {
    const clean = String(id || "").trim();
    if (!clean) return;
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({ type: "obshub-open-trace", traceId: clean }, window.location.origin);
    } else {
      window.open("/jaeger/trace/" + encodeURIComponent(clean), "_blank");
    }
  };
  const isRdScopedUser =
    user &&
    user.role !== "admin" &&
    Array.isArray(user.roles) &&
    user.roles.some((r) => r === "RD-Engineer" || r === "研发工程师");
  if (!isRdScopedUser) {
    const openAlertBtn = btn("一键配告警", () => {
      const f = event.fields || {};
      const svc = f.service_name || f.service || event.store_name || "";
      const kw = (event.level === "ERROR" || event.level === "FATAL") ? String(event.message || "").slice(0, 60) : "";
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({
          type: "obshub-open-alert-wizard",
          payload: { intent: "log_error_burst", target_type: "service", target_name: svc, keyword: kw, env: f.env || "", source: "log-detail" },
        }, window.location.origin);
      }
    });
    tools.append(openAlertBtn);
  }
  const t = pageOfKind("trace");
  const cleanTid = String(event.trace_id || "").trim();
  const hasOtelTid = isValidOtelTraceId(cleanTid);
  if (cleanTid && t) {
    tools.append(
      btn("查看同一追踪 ID", () => {
        dialog.close();
        const center = event.ts ? Date.parse(event.ts) : NaN;
        const win = Number.isFinite(center)
          ? { start: new Date(center - 1800e3).toISOString(), end: new Date(center + 300e3).toISOString() }
          : {};
        history.pushState(
          {},
          "",
          queryURL(uri(t), { trace_id: cleanTid, ...win }),
        );
        showPage();
      }),
    );
    if (hasOtelTid) {
      tools.append(
        btn("耗时瀑布图 ↗", () => {
          dialog.close();
          openWaterfall(cleanTid);
        }),
      );
    }
  }
  tools.append(
    btn("下载此条记录", () => jsonDownload("log-" + event.id + ".json", event)),
  );
  const fields = Object.keys(event.fields || {}).slice(0, 100);
  if (fields.length) {
    const options = select(
      fields.map((f) => ({ value: "fields." + f, name: f })),
      "选择关联字段",
    );
    tools.append(
      options,
      btn("按字段关联", async () => {
        if (!options.value) throw Error("请选择关联字段");
        const center = event.ts ? Date.parse(event.ts) : NaN;
        const win = Number.isFinite(center)
          ? { start: new Date(center - 1800e3).toISOString(), end: new Date(center + 300e3).toISOString() }
          : {};
        const related = await request(
          queryURL("/rd/search/" + event.id + "/related", {
            field: options.value,
            ...win,
          }),
        );
        modal(
          "关联日志 · " + options.value.replace(/^fields\./, ""),
          table(
            related.items || [],
            ["ts", "store_name", "level", "message", "trace_id"],
            eventDetails,
          ),
        );
      }),
    );
  }

  // Dedicated full-width log message section with wrap / stack-highlight / JSON / copy / widen toggles
  const rawMsg = String(event.message || "");
  const lineCount = rawMsg ? rawMsg.split(/\r?\n/).length : 0;
  const byteSize = new Blob([rawMsg]).size;
  const sizeLabel = byteSize >= 1024 ? (byteSize / 1024).toFixed(1) + " KB" : byteSize + " B";
  const prettyJson = tryFormatJsonMessage(rawMsg);
  const hasStack = isStackTraceText(rawMsg);

  // v0.4.6.3: 单行超长日志(>140字符)默认开启自动换行，多行堆栈/SQL默认横向滚动，并记住用户偏好
  const isSingleLong = lineCount === 1 && rawMsg.length > 140;
  const wrapPrefKey = isSingleLong ? "obshub_ld_wrap_single" : "obshub_ld_wrap_multi";
  const savedWrap = localStorage.getItem(wrapPrefKey);
  let wrapOn = savedWrap !== null ? savedWrap === "1" : isSingleLong;
  let stackHighlightOn = hasStack;
  let jsonFormatOn = false;

  const msgSection = el("section", "ld-msg-section");
  const msgHead = el("div", "ld-msg-head");
  const msgTitle = el("div", "ld-msg-title");
  msgTitle.append(
    el("h3", "", "日志正文"),
    el("span", "ld-msg-stat", lineCount + " 行 · " + sizeLabel),
  );
  const msgControls = el("div", "ld-msg-controls");
  const msgPre = el("pre", "ld-msg-pre");

  const renderMsgBody = () => {
    msgPre.classList.toggle("is-wrap", wrapOn);
    if (jsonFormatOn && prettyJson) {
      msgPre.textContent = prettyJson;
    } else if (stackHighlightOn && hasStack) {
      renderStackMessage(msgPre, rawMsg, true);
    } else {
      msgPre.textContent = rawMsg || "—";
    }
  };

  const wrapBtn = btn("自动换行", () => {
    wrapOn = !wrapOn;
    try { localStorage.setItem(wrapPrefKey, wrapOn ? "1" : "0"); } catch {}
    wrapBtn.classList.toggle("is-active", wrapOn);
    renderMsgBody();
  }, "ld-mini-btn" + (wrapOn ? " is-active" : ""));
  wrapBtn.title = "单行长日志默认换行，多行堆栈默认横向滚动；手动切换后自动记住偏好";
  msgControls.append(wrapBtn);

  if (hasStack) {
    const stackBtn = btn("堆栈高亮", () => {
      stackHighlightOn = !stackHighlightOn;
      if (stackHighlightOn) jsonFormatOn = false;
      stackBtn.classList.toggle("is-active", stackHighlightOn);
      renderMsgBody();
    }, "ld-mini-btn is-active");
    stackBtn.title = "高亮异常首行与业务代码帧，折叠冗长框架堆栈";
    msgControls.append(stackBtn);
  }

  if (prettyJson) {
    const jsonBtn = btn("格式化 JSON", () => {
      jsonFormatOn = !jsonFormatOn;
      jsonBtn.classList.toggle("is-active", jsonFormatOn);
      renderMsgBody();
    }, "ld-mini-btn");
    msgControls.append(jsonBtn);
  }

  const copyMsgBtn = btn("复制正文", () => copyText(rawMsg).then(() => toast("已复制日志正文")), "ld-mini-btn");
  const isCompactNow = localStorage.getItem("obshub_ld_drawer_mode") === "compact";
  const widthBtn = btn(isCompactNow ? "宽视图" : "窄视图", () => {
    const compact = dialog.classList.toggle("modal-drawer-compact");
    try { localStorage.setItem("obshub_ld_drawer_mode", compact ? "compact" : "wide"); } catch {}
    widthBtn.textContent = compact ? "宽视图" : "窄视图";
    widthBtn.classList.toggle("is-active", !compact);
  }, "ld-mini-btn" + (isCompactNow ? "" : " is-active"));
  widthBtn.title = "默认固定宽视图，切换后自动记住偏好";
  msgControls.append(copyMsgBtn, widthBtn);

  msgHead.append(msgTitle, msgControls);
  msgSection.append(msgHead, msgPre);
  renderMsgBody();

  const metaBar = buildLogMetaBar(event);
  const fieldsSection = buildLogFieldsSection(event);

  // v0.4.6: 若日志携带非 OTel 36 位业务 UUID，给出友好引导条（避免跳 Jaeger 400）并提供 Logback %X{trace_id} 一键复制
  const extraNodes = [tools, metaBar];
  if (cleanTid && !hasOtelTid && cleanTid.toLowerCase() !== "unavailable") {
    const tip = el("div", "ld-trace-uuid-tip");
    tip.append(
      el(
        "span",
        "",
        "💡 当前 trace_id 为业务 UUID（非 OTel 32 位 TraceID），无法直接查 Jaeger 瀑布图；在 Java Logback 中配置 %X{trace_id} 即可一键互跳。",
      ),
      btn("复制 Logback 模板", () => copyText(LOGBACK_OTEL_SNIPPET).then(() => toast("已复制 Logback %X{trace_id} 模板")), "ld-mini-btn"),
    );
    extraNodes.push(tip);
  }
  extraNodes.push(aiPanel, msgSection, fieldsSection);

  const modalRef = modal("日志详情", ...extraNodes);

  // v0.4.6.3: 抽屉顶部增加「上一条 / 下一条」导航并支持键盘 ↑ / ↓ 连续翻阅
  const navList = Array.isArray(opts && opts.navList) ? opts.navList : null;
  const navIndex = typeof (opts && opts.navIndex) === "number" ? opts.navIndex : -1;
  if (navList && navList.length > 1 && navIndex >= 0 && modalRef && modalRef.headRight) {
    const goTo = (nextIdx) => {
      if (nextIdx < 0 || nextIdx >= navList.length) return;
      eventDetails(navList[nextIdx], { navList, navIndex: nextIdx }).catch(showError);
    };
    const prevBtn = btn("‹ 上一条", () => goTo(navIndex - 1), "ld-nav-btn");
    prevBtn.disabled = navIndex <= 0;
    prevBtn.title = "上一条日志 (↑)";
    const posTag = el("span", "ld-nav-pos", (navIndex + 1) + " / " + navList.length);
    const nextBtn = btn("下一条 ›", () => goTo(navIndex + 1), "ld-nav-btn");
    nextBtn.disabled = navIndex >= navList.length - 1;
    nextBtn.title = "下一条日志 (↓)";
    const navWrap = append(el("div", "ld-nav-wrap"), prevBtn, posTag, nextBtn);
    modalRef.headRight.prepend(navWrap);

    activeDrawerKeyHandler = (e) => {
      if (!dialog.open) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const target = e.target;
      if (target && target.closest && target.closest("input, select, textarea, pre")) return;
      if (e.key === "ArrowUp" || e.key === "[") {
        if (navIndex > 0) {
          e.preventDefault();
          goTo(navIndex - 1);
        }
      } else if (e.key === "ArrowDown" || e.key === "]") {
        if (navIndex < navList.length - 1) {
          e.preventDefault();
          goTo(navIndex + 1);
        }
      }
    };
    document.addEventListener("keydown", activeDrawerKeyHandler);
  }

  if (opts && opts.autoExplain) {
    runExplain(opts.autoExplain, false);
  }
}
function highlightCells(tableNode, needle, selector = "td") {
  const term = needle.toLocaleLowerCase();
  for (const td of tableNode.querySelectorAll(selector)) {
    const str = td.textContent;
    const folded = str.toLocaleLowerCase();
    let pos = 0,
      index = folded.indexOf(term);
    if (index < 0) continue;
    td.replaceChildren();
    while (index >= 0) {
      td.append(
        document.createTextNode(str.slice(pos, index)),
        el("mark", "", str.slice(index, index + needle.length)),
      );
      pos = index + needle.length;
      index = folded.indexOf(term, pos);
    }
    td.append(document.createTextNode(str.slice(pos)));
  }
}
function logRows(items, needle) {
  if (!items.length) return el("div", "empty", "没有匹配的日志");
  const table = el("table", "log-rows"),
    body = el("tbody");
  const heads = el("tr");
  for (const name of ["展开", "时间", "级别", "消息"])
    heads.append(el("th", "", name));
  table.append(append(el("thead"), heads), body);
  for (let rowIdx = 0; rowIdx < items.length; rowIdx++) {
    const item = items[rowIdx];
    const navOpts = { navList: items, navIndex: rowIdx };
    const row = el("tr", "selectable"),
      expand = el("button", "log-expand", "›");
    expand.type = "button";
    expand.setAttribute("aria-label", "展开结构化字段 " + item.id);
    expand.setAttribute("aria-expanded", "false");
    const more = el("tr", "log-expanded");
    expand.onclick = (ev) => {
      ev.stopPropagation();
      const opening = !more.isConnected;
      expand.setAttribute("aria-expanded", String(opening));
      expand.setAttribute(
        "aria-label",
        (opening ? "收起" : "展开") + "结构化字段 " + item.id,
      );
      if (!opening) {
        more.remove();
        return;
      }
      if (!more.childElementCount) {
        const detail = el("td"),
          fields = el("dl", "log-values");
        detail.colSpan = 4;
        const metadata = Object.entries(item).filter(
          ([name]) => name !== "fields",
        );
        for (const [name, value] of [
          ...metadata,
          ...Object.entries(item.fields || {}).map(([k, v]) => [
            "fields." + k,
            v,
          ]),
        ]) {
          append(fields, el("dt", "", name), el("dd", "", pretty(value)));
        }
        more.append(
          append(
            detail,
            fields,
            btn("打开日志详情", () => eventDetails(item, navOpts)),
          ),
        );
      }
      row.after(more);
    };
    row.tabIndex = 0;
    row.setAttribute("aria-label", "查看记录 " + item.id);
    row.onclick = () => eventDetails(item, navOpts).catch(showError);
    row.onkeydown = (ev) => {
      if (ev.target === row && ev.key === "Enter")
        eventDetails(item, navOpts).catch(showError);
    };
    const msg = el("td", "log-message", item.message);
    msg.title = item.message;
    const date = el("time", "", timestamp(item.ts, true));
    date.dateTime = item.ts;
    date.title = item.ts;
    append(
      row,
      append(el("td"), expand),
      append(el("td"), date),
      append(el("td"), el("span", "log-level", item.level || "—")),
      msg,
    );
    if (needle) highlightCells(row, needle, ".log-message");
    body.append(row);
  }
  return append(el("div", "log-scroll"), table);
}

function logResultCards(items, needle, list = el("div", "lq-result-list"), opts = {}) {
  if (!items.length) {
    if (!list.childElementCount) list.append(el("div", "empty", "没有匹配的日志"));
    return list;
  }
  if (!Array.isArray(list.__items)) list.__items = [];
  const baseIdx = list.__items.length;
  list.__items.push(...items);
  for (let localIdx = 0; localIdx < items.length; localIdx++) {
    const item = items[localIdx];
    const itemNavOpts = { navList: list.__items, navIndex: baseIdx + localIdx };
    const fields = item.fields || {};
    const row = el("article", "lq-result-row");
    row.tabIndex = 0;
    row.setAttribute("aria-label", "查看记录 " + (item.id || ""));
    const top = el("div", "lq-result-top");
    const time = el("time", "lq-result-time", timestamp(item.ts, true));
    time.dateTime = item.ts || "";
    time.title = item.ts || "";
    const level = String(item.level || "—");
    const service = fields.service_name || fields.service;
    const server = fields.server_name || fields.host;
    top.append(time, el("span", "lq-level lq-level-" + level.toLowerCase(), level));
    // v0.3.17: 全部环境混合检索时在日志卡片展示 env 标签，便于区分测试与生产日志
    if (opts.showEnv && fields.env) {
      const envTag = el("span", "lq-tag lq-tag-env", "env=" + fields.env);
      envTag.dataset.env = String(fields.env).toLowerCase();
      top.append(envTag);
    }
    if (item.store_name || item.store_id != null)
      top.append(el("span", "lq-tag lq-tag-store", item.store_name || ("store_id=" + item.store_id)));
    if (service)
      top.append(el("span", "lq-tag lq-tag-service", "service_name=" + service));
    if (server)
      top.append(el("span", "lq-tag lq-tag-server", "server_name=" + server));
    if (item.trace_id)
      top.append(el("span", "lq-tag lq-tag-trace", "trace_id=" + item.trace_id));
    const message = el("div", "lq-result-msg", item.message || "");
    message.title = item.message || "";
    const detail = el("div", "lq-result-detail");
    let built = false;
    function toggle(open = !row.classList.contains("expanded")) {
      if (open && !built) {
        built = true;
        const values = el("dl", "lq-result-values");
        const entries = [
          ["ts", item.ts],
          ["level", item.level],
          ["store_id", item.store_id],
          ["trace_id", item.trace_id],
          ...Object.entries(fields).map(([key, value]) => ["fields." + key, value]),
        ];
        for (const [key, value] of entries) {
          if (value === null || value === undefined || value === "") continue;
          const formatted = pretty(value),
            dd = el("dd", "", formatted);
          dd.title = formatted;
          append(values, el("dt", "", key), dd);
        }
        detail.append(
          values,
          append(
            el("div", "lq-result-actions"),
            btn("打开日志详情", () => eventDetails(item, itemNavOpts)),
            btn("✨ AI 排查", () => eventDetails(item, { ...itemNavOpts, autoExplain: "diagnose" }), "ld-btn-ai"),
            btn("译 翻译", () => eventDetails(item, { ...itemNavOpts, autoExplain: "translate" }), "ld-btn-trans"),
          ),
        );
      }
      row.classList.toggle("expanded", open);
      row.setAttribute("aria-expanded", String(open));
    }
    row.append(top, message, detail);
    row.onclick = () => toggle();
    row.onkeydown = (event) => {
      if (event.target !== row) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        toggle();
      }
    };
    detail.onclick = (event) => event.stopPropagation();
    if (needle) highlightCells(row, needle, ".lq-result-msg");
    list.append(row);
  }
  return list;
}

function logKpis(cards) {
  return append(
    el("section", "lq-kpis"),
    ...cards.map(([title, value, hint]) =>
      append(
        el("div", "lq-kpi"),
        el("span", "", title),
        el("strong", "", value),
        hint ? el("small", "", hint) : null,
      ),
    ),
  );
}

function logFields(facets) {
  const aside = el("aside", "log-facets"),
    list = el("ul");
  const filter = el("input");
  filter.type = "search";
  filter.placeholder = "筛选字段";
  filter.setAttribute("aria-label", "筛选可用字段");
  const toggle = btn("‹", () => {
    const closed = aside.classList.toggle("folded");
    toggle.setAttribute("aria-expanded", String(!closed));
    toggle.setAttribute("aria-label", closed ? "展开可用字段" : "收起可用字段");
    toggle.textContent = closed ? "›" : "‹";
  });
  toggle.setAttribute("aria-expanded", "true");
  toggle.setAttribute("aria-label", "收起可用字段");
  aside.append(append(el("header"), el("strong", "", "可用字段"), toggle));
  if (!facets) {
    aside.append(message("字段分布暂时无法读取"));
    return aside;
  }
  const builtins = [
    ["ts", "date"],
    ["level", "keyword"],
    ["message", "text"],
    ["trace_id", "text"],
    ["store_id", "number"],
    ["id", "number"],
    ["bytes", "number"],
  ];
  const rows = [
    ...builtins.map(([name, kind]) => ({ name, kind })),
    ...facets.items.map((item) => ({ ...item, name: "fields." + item.name })),
  ];
  function draw() {
    list.replaceChildren();
    const term = filter.value.trim().toLowerCase();
    for (const item of rows) {
      const docs = (item.definitions || [])
        .map((x) => x.description)
        .filter(Boolean)
        .join(" / ");
      if (!(item.name + " " + docs).toLowerCase().includes(term)) continue;
      const line = el("li"),
        codeEl = el("code", "", item.name),
        meta = el("small", "", item.kind + (item.occurrences != null ? " · " + num(item.occurrences) : ""));
      codeEl.title = item.name;
      append(line, codeEl, meta);
      if (docs) line.append(el("span", "log-field-doc", docs));
      list.append(line);
    }
    if (!list.childElementCount) list.append(el("li", "", "没有匹配字段"));
  }
  filter.oninput = draw;
  draw();
  aside.append(
    filter,
    list,
    note("最近 " + num(facets.sampled_events) + " 条匹配记录"),
  );
  return aside;
}

async function logSearchWorkbench(area, p) {
  const initial = new URLSearchParams(location.search),
    bareEntry = initial.size === 0,
    pageTicket = ticket,
    form = el("form", "lq-query-panel"),
    root = el("section", "log-workbench lq-page"),
    results = el("div", "log-results lq-results");
  const recent = [
    ["1m", 1],
    ["5m", 5],
    ["15m", 15],
    ["1h", 60],
    ["4h", 240],
    ["24h", 1440],
    ["7d", 10080],
    ["30d", 43200],
  ];
  const [stores, envResp] = await Promise.all([
    request("/rd/search/stores"),
    request("/rd/search/envs").catch(() => ({
      items: [
        { code: "test", name: "测试环境", color: "blue", sort_order: 1, is_default: true, configured: true },
        { code: "prod", name: "生产环境", color: "red", sort_order: 2, is_default: false, configured: true },
      ],
      discovered: [],
      default_env: "test",
    })),
  ]);
  if (pageTicket !== ticket) return;
  const storeItems = stores.items || [];
  let configuredEnvs = Array.isArray(envResp?.items) ? envResp.items : [];
  let discoveredEnvs = Array.isArray(envResp?.discovered) ? envResp.discovered : [];
  let defaultEnv = envResp?.default_env || "test";
  let activeEnv = defaultEnv;
  function allEnvOptions() {
    const seen = new Set(configuredEnvs.map((e) => e.code));
    return [...configuredEnvs, ...discoveredEnvs.filter((d) => !seen.has(d.code))];
  }
  function envMeta(code) {
    if (code === "all") return { code: "all", name: "全部", color: "slate" };
    return allEnvOptions().find((e) => e.code === code) || { code, name: code, color: "slate" };
  }
  function envLabelText(code) {
    if (code === "all") return "全部";
    const m = envMeta(code);
    return m.name && m.name !== m.code ? `${m.name} (${m.code})` : m.code;
  }
  const STORE_CATS = [
    { id: "all", label: "全部日志库", tag: "" },
    { id: "business", label: "业务日志库", tag: "Vector" },
    { id: "middleware", label: "中间件日志库", tag: "Vector" },
    { id: "platform", label: "平台与审计库", tag: "YXL" },
    { id: "metrics", label: "指标告警事件", tag: "Categraf" },
  ];
  function storeCategory(name) {
    const text = String(name || "");
    if (/(metric|alert|categraf|vmalert)/i.test(text)) return "metrics";
    if (/(audit|yxl|platform|security)/i.test(text)) return "platform";
    if (/(middleware|mysql|redis|kafka|nginx|sys|journal|docker)/i.test(text)) return "middleware";
    return "business";
  }
  // v0.3.16: 识别日志库名称中的显式环境标识（无显式标识视为跨环境共享库）
  function storeExplicitEnv(name) {
    const tokens = String(name || "").toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
    const known = new Set(allEnvOptions().map((e) => e.code));
    known.add("prod");
    known.add("production");
    known.add("test");
    known.add("testing");
    for (const t of tokens) {
      if (t === "production") return "prod";
      if (t === "testing") return "test";
      if (known.has(t)) return t;
    }
    return "";
  }
  function storeMatchesEnv(s) {
    if (!activeEnv || activeEnv === "all") return true;
    const cat = storeCategory(s.name);
    if (cat === "platform" || cat === "metrics") return true;
    const exp = storeExplicitEnv(s.name);
    return !exp || exp === activeEnv;
  }
  const store = el("select");
  let activeCategory = "all";
  function renderStoreOptions(keepValue) {
    const prev = keepValue !== undefined ? keepValue : store.value;
    store.replaceChildren();
    const blank = el("option", "", activeCategory === "all" ? "所有可见日志库" : "该分类下全部日志库");
    blank.value = "";
    store.append(blank);
    for (const cat of STORE_CATS.slice(1)) {
      if (activeCategory !== "all" && activeCategory !== cat.id) continue;
      const items = storeItems.filter((s) => storeCategory(s.name) === cat.id && storeMatchesEnv(s));
      if (!items.length) continue;
      const group = el("optgroup");
      group.label = cat.label + "（" + cat.tag + "）";
      for (const s of items) {
        const opt = el("option", "", s.name);
        opt.value = String(s.id);
        group.append(opt);
      }
      store.append(group);
    }
    store.value = [...store.options].some((o) => o.value === prev) ? prev : "";
  }
  const mode = select(
      [
        { value: "query_string", name: "KQL / Lucene" },
        { value: "q", name: "正文包含" },
      ],
      null,
    ),
    levels = select(
      [
        "TRACE",
        "DEBUG",
        "INFO",
        "NOTICE",
        "WARN",
        "ERROR",
        "FATAL",
        "CRITICAL",
      ].map((name) => ({ name, value: name })),
      "所有级别",
    ),
    input = el("input"),
    lineInput = el("input"),
    since = el("input"),
    until = el("input");
  if (initial.get("store_id") && !storeItems.some((s) => String(s.id) === initial.get("store_id"))) {
    area.append(message("当前日志库不可用或无权访问"), btn("返回日志查询", () => navigate(p)));
    return;
  }
  renderStoreOptions(
    bareEntry && storeItems.length === 1
      ? String(storeItems[0].id)
      : initial.get("store_id") || "",
  );
  input.name = "query_string";
  input.autocomplete = "off";
  lineInput.name = "q";
  lineInput.autocomplete = "off";
  // 界面精简（yxl-0.014-ha-rc.1）：已隐藏 KQL 框并统一为「Label + 关键词」组合检索，默认固定走 query_string 模式
  mode.value = "query_string";
  function updateHint() {
    input.placeholder = '例：fields.service_name:"obshub-demo-api" AND level:ERROR';
  }
  mode.onchange = () => {
    updateHint();
    syncInputFromLabels();
  };
  updateHint();
  let manualKql = initial.get("query_string") || "";
  let lineText = initial.get("q") || "";
  input.value = manualKql;
  lineInput.value = lineText;
  levels.value = initial.get("level") || "";
  for (const control of [since, until]) {
    control.type = "datetime-local";
    control.step = "any";
  }
  if (initial.has("start"))
    since.value = localDateInput(new Date(initial.get("start")));
  if (initial.has("end")) until.value = localDateInput(new Date(initial.get("end")));
  const size = 50;
  // 优化（yxl-0.020-ha-rc.1）：默认快捷时间窗口统一为 15m，补充常用 4h 档位
  const DEFAULT_RANGE = "15m";
  const QUICK_RANGES = ["5m", "15m", "1h", "4h", "24h", "7d"];
  // 根据 URL 的 start/end 自动识别是否对应某个快捷相对时间窗口（用于刷新/分享链接回显高亮）
  function inferRangeFromDates(startStr, endStr) {
    if (!startStr || !endStr) return "";
    const s = new Date(startStr).getTime();
    const e = new Date(endStr).getTime();
    if (!Number.isFinite(s) || !Number.isFinite(e) || e <= s) return "";
    // 仅当结束时间接近当前（5 分钟内）时视为相对时间窗口
    if (Math.abs(Date.now() - e) > 5 * 60000) return "";
    const spanSec = (e - s) / 1000;
    for (const label of QUICK_RANGES) {
      const pair = recent.find(([k]) => k === label);
      if (!pair) continue;
      if (Math.abs(spanSec - pair[1] * 60) <= 15) return label;
    }
    return "";
  }
  const hasExplicitWindow = initial.has("start") || initial.has("end");
  let range = recent.some(([label]) => label === initial.get("range"))
      ? initial.get("range")
      : hasExplicitWindow
        ? inferRangeFromDates(initial.get("start"), initial.get("end"))
        : DEFAULT_RANGE,
    seq = 0,
    applied = null,
    resultQuery = null,
    resultList = null,
    resultStatus = null,
    resultBackend = "",
    resultText = "",
    loadedItems = [],
    totalCount = 0,
    loadingMore = false;

  // 采集域分类隔离辅助（yxl-0.016-ha-rc.1）：按分类获取可见日志库 ID 列表，防止多库或空分类误查全库
  function categoryStoreIds(catId) {
    return storeItems
      .filter((s) => (catId === "all" || storeCategory(s.name) === catId) && storeMatchesEnv(s))
      .map((s) => s.id);
  }
  const catBar = el("div", "lq-cats");
  catBar.append(el("span", "lq-cats-title", "采集域："));
  function renderCatBar() {
    for (const pill of catBar.querySelectorAll(".lq-cat")) {
      const catId = pill.dataset.cat;
      const cnt = categoryStoreIds(catId).length;
      pill.classList.toggle("active", catId === activeCategory);
      pill.classList.toggle("lq-cat-empty", catId !== "all" && !cnt);
      const cntEl = pill.querySelector(".lq-cat-cnt");
      if (cntEl) cntEl.textContent = String(cnt);
    }
  }
  for (const cat of STORE_CATS) {
    const ids = categoryStoreIds(cat.id);
    const pill = el("button", "lq-cat" + (cat.id !== "all" && !ids.length ? " lq-cat-empty" : ""));
    pill.type = "button";
    pill.dataset.cat = cat.id;
    pill.append(document.createTextNode(cat.label));
    if (cat.tag) pill.append(el("span", "lq-cat-tag lq-tag-" + cat.id, cat.tag));
    pill.append(el("span", "lq-cat-cnt", String(ids.length)));
    if (cat.id !== "all" && !ids.length) pill.title = "当前采集域下暂无日志库";
    pill.onclick = () => {
      activeCategory = cat.id;
      renderCatBar();
      renderStoreOptions("");
      const visibleIds = categoryStoreIds(cat.id);
      if (cat.id !== "all" && visibleIds.length === 1) store.value = String(visibleIds[0]);
      run();
    };
    catBar.append(pill);
  }
  renderCatBar();

  // v0.3.16: 运行环境顶部切换栏（<=4 个用分段按钮，>4 个自动切换下拉框 + 自定义管理弹窗）
  const envBar = el("div", "lq-env-bar");
  function selectEnv(nextCode, shouldRun = true) {
    activeEnv = nextCode || "all";
    labelCache.clear();
    renderCatBar();
    renderStoreOptions();
    renderEnvBar();
    if (shouldRun) run();
  }
  function openEnvManageModal() {
    // v0.3.17: 非管理员用户展示只读提示，避免填写后提交报 403
    const isAdmin = user?.role === "admin";
    const bodyWrap = el("div", "stack");
    const listBox = el("div", "lq-env-modal-list");
    const codeIn = el("input");
    codeIn.placeholder = "小写编码，如 uat / staging / gray";
    const nameIn = el("input");
    nameIn.placeholder = "显示名称，如 预发环境";
    const colorSel = select([
      { value: "blue", name: "蓝色（测试/常规）" },
      { value: "red", name: "红色（生产警示）" },
      { value: "orange", name: "橙色（预发/灰度）" },
      { value: "green", name: "绿色（开发/本地）" },
      { value: "purple", name: "紫色（压测/专项）" },
      { value: "slate", name: "灰蓝（其他）" },
    ]);
    colorSel.value = "blue";
    const sortIn = el("input");
    sortIn.type = "number";
    sortIn.value = "10";
    const defChk = el("input");
    defChk.type = "checkbox";

    function drawModalList() {
      listBox.replaceChildren();
      for (const item of configuredEnvs) {
        const row = el("div", "lq-env-modal-row");
        const badge = el("span", "lq-env-badge", item.name + " (" + item.code + ")");
        badge.dataset.color = item.color || "blue";
        const info = append(el("div", "lq-env-modal-info"), badge);
        if (item.is_default) info.append(el("span", "", "默认"));
        const acts = el("div", "lq-env-modal-actions");
        if (isAdmin) {
          if (!item.is_default) {
            const setDef = btn("设为默认", async () => {
              const res = await request("/rd/search/envs", "POST", { ...item, is_default: true });
              configuredEnvs = res.items || [];
              defaultEnv = res.default_env || defaultEnv;
              drawModalList();
              renderEnvBar();
            });
            acts.append(setDef);
          }
          const editBtn = btn("编辑", () => {
            codeIn.value = item.code;
            nameIn.value = item.name;
            colorSel.value = item.color || "blue";
            sortIn.value = String(item.sort_order ?? 10);
            defChk.checked = Boolean(item.is_default);
          });
          acts.append(editBtn);
          if (configuredEnvs.length > 1) {
            const delBtn = btn("删除", async () => {
              try {
                const res = await request("/rd/search/envs/" + encodeURIComponent(item.code), "DELETE");
                configuredEnvs = res.items || [];
                defaultEnv = res.default_env || "test";
                if (activeEnv === item.code) activeEnv = defaultEnv;
                drawModalList();
                renderEnvBar();
              } catch (e) {
                showError(e);
              }
            });
            acts.append(delBtn);
          }
        }
        append(row, info, acts);
        listBox.append(row);
      }
      const unconfigured = discoveredEnvs.filter((d) => !configuredEnvs.some((c) => c.code === d.code));
      for (const d of unconfigured) {
        const row = el("div", "lq-env-modal-row");
        const badge = el("span", "lq-env-badge", d.code + "（自动发现）");
        badge.dataset.color = "slate";
        const acts = el("div", "lq-env-modal-actions");
        if (isAdmin) {
          const adopt = btn("录入配置", () => {
            codeIn.value = d.code;
            nameIn.value = d.code;
            colorSel.value = "orange";
            sortIn.value = "20";
            defChk.checked = false;
          });
          acts.append(adopt);
        }
        append(row, append(el("div", "lq-env-modal-info"), badge), acts);
        listBox.append(row);
      }
    }
    drawModalList();

    if (!isAdmin) {
      append(bodyWrap, note("当前账号为只读权限，仅管理员可新增、编辑或删除运行环境。"), listBox);
      modal("运行环境列表", bodyWrap);
      return;
    }

    const saveBtn = el("button", "primary", "保存环境配置");
    saveBtn.type = "submit";
    const addForm = append(
      el("form", "stack"),
      labeled("环境编码 (fields.env)", codeIn),
      labeled("显示名称", nameIn),
      labeled("标识颜色", colorSel),
      labeled("排序权重", sortIn),
      append(el("label", "field"), el("span", "", "设为默认进入环境"), defChk),
      saveBtn,
    );
    addForm.onsubmit = async (ev) => {
      ev.preventDefault();
      saveBtn.disabled = true;
      try {
        const res = await request("/rd/search/envs", "POST", {
          code: codeIn.value.trim().toLowerCase(),
          name: nameIn.value.trim(),
          color: colorSel.value,
          sort_order: Number(sortIn.value) || 10,
          is_default: defChk.checked,
        });
        configuredEnvs = res.items || [];
        defaultEnv = res.default_env || defaultEnv;
        codeIn.value = "";
        nameIn.value = "";
        defChk.checked = false;
        drawModalList();
        renderEnvBar();
        toast("环境配置已保存");
      } catch (e) {
        showError(e);
      } finally {
        saveBtn.disabled = false;
      }
    };
    append(bodyWrap, listBox, addForm);
    modal("自定义运行环境", bodyWrap);
  }
  function renderEnvBar() {
    envBar.replaceChildren();
    envBar.append(el("span", "lq-cats-title", "环境："));
    const envs = allEnvOptions();
    if (envs.length <= 4) {
      const seg = el("div", "lq-env-seg");
      for (const item of envs) {
        const b = el("button", "lq-env-btn" + (activeEnv === item.code ? " active" : ""));
        b.type = "button";
        b.dataset.env = item.code;
        b.dataset.color = item.color || "blue";
        b.append(el("span", "lq-env-dot"), document.createTextNode(envLabelText(item.code)));
        b.onclick = () => selectEnv(item.code);
        seg.append(b);
      }
      const allBtn = el("button", "lq-env-btn" + (activeEnv === "all" ? " active" : ""));
      allBtn.type = "button";
      allBtn.dataset.env = "all";
      allBtn.dataset.color = "slate";
      allBtn.textContent = "全部";
      allBtn.onclick = () => selectEnv("all");
      seg.append(allBtn);
      envBar.append(seg);
    } else {
      const sel = el("select", "lq-env-select");
      for (const item of envs) {
        const opt = el("option", "", envLabelText(item.code));
        opt.value = item.code;
        sel.append(opt);
      }
      const allOpt = el("option", "", "全部环境");
      allOpt.value = "all";
      sel.append(allOpt);
      sel.value = [...sel.options].some((o) => o.value === activeEnv) ? activeEnv : "all";
      sel.onchange = () => selectEnv(sel.value);
      envBar.append(sel);
    }
    const manageBtn = el("button", "lq-env-manage-btn", "⚙ 自定义");
    manageBtn.type = "button";
    manageBtn.title = "新增或管理自定义运行环境";
    manageBtn.onclick = openEnvManageModal;
    envBar.append(manageBtn);
  }

  const LABEL_DEFS = [
    { key: "service_name", label: "服务名称", fields: ["fields.service_name", "fields.service"] },
    { key: "server_name", label: "服务器节点", fields: ["fields.server_name", "fields.host"] },
    { key: "env", label: "运行环境", fields: ["fields.env"] },
    { key: "log_type", label: "日志类型", fields: ["fields.log_type"] },
    { key: "collector", label: "采集器", fields: ["fields.collector"] },
  ];
  const labelTitle = (key) => LABEL_DEFS.find((d) => d.key === key)?.label || key;
  const labelCache = new Map();
  let nextChipId = 2;
  let labelChips = [
    { id: 1, key: "service_name", op: "=", value: "", field: "" },
  ];

  // 刷新页面或从 URL 恢复时，将 query_string 中属于 Label 的条件还原回 labelChips，
  // 避免残留到 manualKql 导致后续切换 server_name/service_name 时与旧条件 AND 互斥。
  function hydrateLabelsFromKql(rawKql) {
    const text = (rawKql || "").trim();
    if (!text) return "";
    // 按顶层 AND 拆分（跳过括号内部与引号内部）
    const parts = [];
    let buf = "", depth = 0, inQuote = false, esc = false;
    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (esc) { buf += ch; esc = false; continue; }
      if (ch === "\\" && inQuote) { buf += ch; esc = true; continue; }
      if (ch === '"') { inQuote = !inQuote; buf += ch; continue; }
      if (!inQuote) {
        if (ch === "(") depth++;
        else if (ch === ")" && depth > 0) depth--;
        if (depth === 0 && /^\s+AND\s+/i.test(text.slice(i))) {
          const m = text.slice(i).match(/^\s+AND\s+/i);
          parts.push(buf.trim());
          buf = "";
          i += m[0].length - 1;
          continue;
        }
      }
      buf += ch;
    }
    if (buf.trim()) parts.push(buf.trim());

    const fieldToKey = new Map();
    for (const def of LABEL_DEFS) {
      for (const f of def.fields) fieldToKey.set(f, def.key);
    }
    function parseClause(clause) {
      let s = clause.trim();
      if (s.startsWith("(") && s.endsWith(")")) {
        const inner = s.slice(1, -1).trim();
        const sub = inner.split(/\s+(?:OR|AND)\s+/i).map((x) => x.trim()).filter(Boolean);
        const parsed = sub.map(parseSingle);
        if (parsed.length && parsed.every(Boolean) && parsed.every((p) => p.key === parsed[0].key && p.op === parsed[0].op && p.value === parsed[0].value)) {
          return { key: parsed[0].key, op: parsed[0].op, value: parsed[0].value, field: "" };
        }
        return null;
      }
      return parseSingle(s);
    }
    function parseSingle(s) {
      let m = s.match(/^(NOT\s+)?(fields\.[A-Za-z_][A-Za-z0-9_]*):"((?:\\.|[^"\\])*)"$/i);
      if (m) {
        const key = fieldToKey.get(m[2]);
        if (!key) return null;
        return { key, op: m[1] ? "!=" : "=", value: m[3].replace(/\\"/g, '"').replace(/\\\\/g, "\\"), field: m[2] };
      }
      m = s.match(/^(fields\.[A-Za-z_][A-Za-z0-9_]*):([^\s()"]+)\*$/);
      if (m) {
        const key = fieldToKey.get(m[1]);
        if (!key) return null;
        return { key, op: "=~", value: m[2], field: m[1] };
      }
      return null;
    }

    const remaining = [];
    for (const part of parts) {
      const hit = parseClause(part);
      if (!hit) { remaining.push(part); continue; }
      const existing = labelChips.find((c) => c.key === hit.key && !c.value);
      if (existing) {
        existing.op = hit.op;
        existing.value = hit.value;
        existing.field = hit.field;
      } else {
        labelChips.push({ id: nextChipId++, ...hit });
      }
    }
    return remaining.join(" AND ");
  }
  manualKql = hydrateLabelsFromKql(manualKql);
  // v0.3.16: 优先使用 URL env 参数，其次兼容从 query_string 的 fields.env 条件自动回显，默认选中测试环境
  const urlEnv = (initial.get("env") || "").trim().toLowerCase();
  if (urlEnv) {
    activeEnv = urlEnv;
  } else {
    const envChip = labelChips.find((c) => c.key === "env" && c.op === "=" && c.value.trim());
    if (envChip) {
      activeEnv = envChip.value.trim().toLowerCase();
      labelChips = labelChips.filter((c) => c.id !== envChip.id);
    }
  }
  renderCatBar();
  renderStoreOptions();
  renderEnvBar();

  function isSharedPlatformScope() {
    if (store.value) {
      const sObj = storeItems.find((s) => String(s.id) === String(store.value));
      if (sObj) {
        const cat = storeCategory(sObj.name);
        return cat === "platform" || cat === "metrics";
      }
    }
    return activeCategory === "platform" || activeCategory === "metrics";
  }
  function hasExplicitEnvFilter() {
    return (
      labelChips.some((c) => c.key === "env" && c.value.trim()) ||
      /\bfields\.env\b/.test(manualKql)
    );
  }
  function envKqlClause() {
    if (!activeEnv || activeEnv === "all" || isSharedPlatformScope() || hasExplicitEnvFilter()) {
      return "";
    }
    const esc = activeEnv.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
    return `fields.env:"${esc}"`;
  }

  const labelBar = el("div", "lq-bar");
  const labelChipsWrap = el("div", "lq-chips");
  append(labelBar, labelChipsWrap);

  function chipToKql(chip) {
    const val = chip.value.trim();
    if (!val) return "";
    const def = LABEL_DEFS.find((d) => d.key === chip.key);
    const fields = chip.field ? [chip.field] : (def ? def.fields : ["fields." + chip.key]);
    const esc = val.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
    const exprs = fields.map((f) =>
      chip.op === "!=" ? `NOT ${f}:"${esc}"`
      : chip.op === "=~" ? `${f}:${esc}*`
      : `${f}:"${esc}"`
    );
    if (exprs.length === 1) return exprs[0];
    return chip.op === "!=" ? "(" + exprs.join(" AND ") + ")" : "(" + exprs.join(" OR ") + ")";
  }
  function labelKql() {
    return labelChips.map(chipToKql).filter(Boolean).join(" AND ");
  }
  function syncInputFromLabels() {
    const auto = labelKql();
    input.dataset.auto = auto;
    if (mode.value === "q") {
      input.disabled = true;
      input.value = auto;
      input.placeholder = "正文包含模式下使用左侧关键词框；Label 条件仍会自动追加";
    } else {
      input.disabled = false;
      updateHint();
      input.value = [manualKql.trim(), auto].filter(Boolean).join(" AND ");
    }
  }
  input.oninput = () => {
    const auto = input.dataset.auto || "";
    const current = input.value;
    if (auto && current.endsWith(auto)) {
      manualKql = current.slice(0, -auto.length).replace(/\s+AND\s*$/i, "").trim();
    } else {
      manualKql = current.trim();
      input.dataset.auto = "";
    }
  };
  lineInput.oninput = () => {
    lineText = lineInput.value;
  };

  async function fetchLabelValues(chip) {
    const def = LABEL_DEFS.find((d) => d.key === chip.key);
    const fields = def ? def.fields : ["fields." + chip.key];
    const now = new Date();
    const endIso = until.value ? new Date(until.value).toISOString() : now.toISOString();
    const fallbackStart = new Date(new Date(endIso).getTime() - 24 * 3600000);
    const startDate = since.value ? new Date(since.value) : fallbackStart;
    const startIso = (Number.isFinite(startDate.getTime()) ? startDate : fallbackStart).toISOString();
    // 体验优化（yxl-0.015-ha-rc.1）：拉取顶层维度 server_name 时不受 service_name 反向过滤锁死，确保随时可切换所有节点
    const baseOtherKql = labelChips
      .filter((c) => c.id !== chip.id && !(chip.key === "server_name" && c.key === "service_name"))
      .map(chipToKql)
      .filter(Boolean)
      .join(" AND ");
    const envClause = chip.key === "env" ? "" : envKqlClause();
    const otherKql = [envClause, baseOtherKql].filter(Boolean).join(" AND ");
    // 采集域范围同步到标签候选查询（yxl-0.016-ha-rc.1）：空分类直接返回空列表，多库分类精确传 store_ids
    const scopedIds = !store.value && activeCategory !== "all" ? categoryStoreIds(activeCategory) : null;
    if (scopedIds && !scopedIds.length) return { items: [], degraded: false };
    const cacheKey = JSON.stringify([activeEnv, activeCategory, store.value, scopedIds, fields, otherKql, startIso.slice(0, 13), endIso.slice(0, 13)]);
    const hit = labelCache.get(cacheKey);
    if (hit && Date.now() - hit.at < 300000) return { items: hit.items, degraded: false };
    const merged = new Map();
    let hadError = false;
    await Promise.all(fields.map(async (field) => {
      try {
        const body = { group_by: [field], metric: "count", limit: 100, start: startIso, end: endIso };
        if (store.value) body.store_id = Number(store.value);
        else if (scopedIds) body.store_ids = scopedIds;
        if (otherKql) body.query_string = otherKql;
        const res = await request("/rd/query", "POST", body);
        for (const item of res.items || []) {
          const v = item.dimensions ? item.dimensions[field] : null;
          if (v === null || v === undefined || v === "") continue;
          const sval = String(v);
          const prev = merged.get(sval);
          const count = Number(item.count ?? item.value ?? 0);
          if (!prev || count > prev.count) merged.set(sval, { value: sval, count, field });
        }
      } catch (_) {
        hadError = true;
      }
    }));
    const items = [...merged.values()].sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));
    // 修复（yxl-0.018-ha-rc.1）：聚合接口失败且无结果时不写入 5 分钟 labelCache，避免瞬时 503 导致下拉框长时间卡死在本地样本
    if (!hadError || items.length > 0) {
      labelCache.set(cacheKey, { at: Date.now(), items });
    }
    return { items, degraded: hadError && !items.length };
  }

  function localLabelValues(fields) {
    const counts = new Map();
    for (const item of loadedItems) {
      const seenInItem = new Set();
      for (const field of fields) {
        const value = item.fields?.[field.slice(7)];
        if (value === null || value === undefined || value === "") continue;
        const key = String(value);
        if (seenInItem.has(key)) continue;
        seenInItem.add(key);
        const current = counts.get(key);
        if (current) current.count++;
        else counts.set(key, { value: key, count: 1, field });
      }
    }
    return [...counts.values()].sort(
      (a, b) => b.count - a.count || a.value.localeCompare(b.value),
    );
  }

  function renderLabelChips() {
    labelChipsWrap.replaceChildren();
    for (const chip of labelChips) {
      const box = el("div", "lq-chip");
      const keySel = el("select", "lq-key");
      for (const d of LABEL_DEFS) {
        const opt = el("option", "", d.label || d.key);
        opt.value = d.key;
        keySel.append(opt);
      }
      keySel.value = chip.key;
      keySel.onchange = () => {
        chip.key = keySel.value;
        chip.value = "";
        chip.field = "";
        syncInputFromLabels();
        renderLabelChips();
  syncInputFromLabels();
      };
      const opSel = el("select", "lq-op");
      for (const [v, t] of [["=", "等于"], ["!=", "不等于"], ["=~", "前缀匹配"]]) {
        const opt = el("option", "", t);
        opt.value = v;
        opSel.append(opt);
      }
      opSel.value = chip.op;
      opSel.onchange = () => {
        chip.op = opSel.value;
        syncInputFromLabels();
        if (chip.value.trim()) run();
      };
      const combo = el("div", "lq-combo");
      const valInput = el("input", "lq-val");
      valInput.type = "text";
      valInput.autocomplete = "off";
      valInput.value = chip.value;
      valInput.placeholder = "选择或输入" + labelTitle(chip.key);
      const menu = el("div", "lq-menu");
      let loaded = [];
      let userTyped = false;
      let degradedHint = false;
      function drawMenu(needle) {
        menu.replaceChildren();
        if (degradedHint) {
          menu.append(el("div", "lq-empty", "聚合查询超时，当前仅显示本页样本（点击重试）"));
        }
        const q = (needle || "").trim().toLowerCase();
        const filtered = loaded.filter((x) => !q || x.value.toLowerCase().includes(q));
        if (!filtered.length) {
          if (!degradedHint) menu.append(el("div", "lq-empty", "无候选值，可直接输入后回车"));
          return;
        }
        for (const item of filtered) {
          const row = el("div", "lq-opt" + (item.value === chip.value ? " selected" : ""));
          row.append(el("span", "", item.value), el("span", "lq-cnt", num(item.count)));
          row.onmousedown = (ev) => {
            ev.preventDefault();
            const changed = chip.value !== item.value;
            chip.value = item.value;
            chip.field = item.field;
            valInput.value = item.value;
            menu.classList.remove("open");
            // 切换 server_name 主机时，自动清空旧主机残留的 service_name，避免跨主机互斥查出 0 条
            if (chip.key === "server_name" && changed) {
              for (const other of labelChips) {
                if (other.key === "service_name" && other.value) {
                  other.value = "";
                  other.field = "";
                }
              }
              renderLabelChips();
            }
            syncInputFromLabels();
            run();
          };
          menu.append(row);
        }
      }
      // 体验优化（yxl-0.015-ha-rc.1）：聚焦或点击时直接展示全部可选项（不必先清空当前值），并全选文本方便直接打字过滤
      async function openAllCandidates() {
        for (const m of labelBar.querySelectorAll(".lq-menu.open")) m.classList.remove("open");
        userTyped = false;
        degradedHint = false;
        const def = LABEL_DEFS.find((d) => d.key === chip.key);
        const local = localLabelValues(def ? def.fields : ["fields." + chip.key]);
        loaded = local;
        if (local.length) drawMenu("");
        else menu.replaceChildren(el("div", "lq-empty", "正在加载候选值…"));
        menu.classList.add("open");
        const { items, degraded } = await fetchLabelValues(chip);
        if (items.length) loaded = items;
        degradedHint = degraded;
        if (document.activeElement === valInput) drawMenu(userTyped ? valInput.value : "");
      }
      valInput.onfocus = () => {
        if (valInput.value) valInput.select();
        openAllCandidates();
      };
      valInput.onclick = () => {
        if (!menu.classList.contains("open")) openAllCandidates();
      };
      valInput.oninput = () => {
        userTyped = true;
        chip.value = valInput.value;
        chip.field = "";
        syncInputFromLabels();
        drawMenu(valInput.value);
        menu.classList.add("open");
      };
      valInput.onkeydown = (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          menu.classList.remove("open");
          syncInputFromLabels();
          run();
        }
      };
      valInput.onblur = () => setTimeout(() => menu.classList.remove("open"), 150);
      append(combo, valInput, menu);

      const rm = el("button", "lq-rm", "×");
      rm.type = "button";
      rm.title = "移除标签";
      rm.onclick = () => {
        labelChips = labelChips.filter((c) => c.id !== chip.id);
        syncInputFromLabels();
        renderLabelChips();
  syncInputFromLabels();
        run();
      };
      append(box, keySel, opSel, combo, rm);
      labelChipsWrap.append(box);
    }
    const addBtn = el("button", "lq-add", "+ 添加条件");
    addBtn.type = "button";
    addBtn.onclick = () => {
      const used = new Set(labelChips.map((c) => c.key));
      const next = (LABEL_DEFS.find((d) => !used.has(d.key)) || LABEL_DEFS[0]).key;
      labelChips.push({ id: nextChipId++, key: next, op: "=", value: "", field: "" });
      renderLabelChips();
  syncInputFromLabels();
    };
    labelChipsWrap.append(addBtn);
  }
  renderLabelChips();
  syncInputFromLabels();
  syncInputFromLabels();

  const shortcuts = el("div", "log-presets lq-ranges");
  shortcuts.setAttribute("aria-label", "快捷时间范围");
  const submit = el("button", "primary", "查询");
  submit.type = "submit";
  const tasks = pages.find((x) => x.id === "exports");
  // 优化（yxl-0.021-ha-rc.1）：导出支持自选条数上限（最高 50,000 条）、格式（智能/CSV.GZ/CSV/JSONL）及是否包含 fields
  const exportBtn = btn(
    "导出日志",
    () => {
      if (!applied) return;
      const limitSel = select([
        { value: "1000", name: "最多 1,000 条" },
        { value: "5000", name: "最多 5,000 条（默认）" },
        { value: "20000", name: "最多 20,000 条" },
        { value: "50000", name: "最多 50,000 条" },
      ]);
      limitSel.value = "5000";
      const fmtOptions = [
        { value: "md", name: "Markdown（默认，排查文档 / 粘贴复盘）" },
        { value: "txt", name: "TXT（纯文本日志，直接阅读 / grep）" },
        { value: "auto", name: "智能（<1MB 明文 CSV，>=1MB 自动 CSV.GZ 压缩）" },
        { value: "csv", name: "CSV（明文，Excel 直接打开）" },
        { value: "csv.gz", name: "CSV.GZ（压缩，适合大导出）" },
        { value: "jsonl", name: "JSONL（结构化，适合脚本分析）" },
      ];
      const fmtSel = select(fmtOptions);
      const savedFmt = localStorage.getItem("obshub_export_format") || "md";
      fmtSel.value = fmtOptions.some((o) => o.value === savedFmt) ? savedFmt : "md";
      const fmtHint = note("超过单次体积上限（50 MB）时将自动截断保留已导出数据，不再整单失败。");
      const syncExportHint = () => {
        if ((fmtSel.value === "md" || fmtSel.value === "txt") && Number(limitSel.value) >= 20000) {
          fmtHint.textContent = "大批量导出明文 Markdown/TXT 体积较大；如需表格筛选或更小体积，建议改用 CSV.GZ。";
        } else {
          fmtHint.textContent = "超过单次体积上限（50 MB）时将自动截断保留已导出数据，不再整单失败。";
        }
      };
      fmtSel.onchange = syncExportHint;
      limitSel.onchange = syncExportHint;
      syncExportHint();
      const fieldsChk = el("input");
      fieldsChk.type = "checkbox";
      fieldsChk.checked = true;
      const fieldsWrap = append(
        el("label", "field"),
        el("span", "", "包含 fields 扩展字段（取消勾选可提速 20%~40%）"),
        fieldsChk,
      );
      const submitExport = btn("开始后台导出", async () => {
        const chosenFmt = fmtSel.value || "md";
        try { localStorage.setItem("obshub_export_format", chosenFmt); } catch {}
        const payload = {
          ...applied,
          limit: Number(limitSel.value) || 5000,
          format: chosenFmt,
          include_fields: fieldsChk.checked,
          async: true,
        };
        const task = await request("/rd/exports", "POST", payload);
        dialog.close();
        toast("导出任务 #" + task.id + " 已提交，请在「导出任务」查看进度并下载");
      }, "primary");
      modal(
        "导出当前查询日志",
        labeled("导出条数上限", limitSel),
        labeled("文件格式", fmtSel),
        fieldsWrap,
        fmtHint,
        append(el("div", "toolbar"), submitExport),
      );
    },
    "log-export",
  );
  exportBtn.title = "导出当前查询结果，支持最高 50,000 条流式导出";
  const saveViewBtn = btn("保存视图", saveCurrentView);
  saveViewBtn.title = "保存当前查询条件，之后可从「保存的检索」中再次执行";
  const quickAlertBtn = btn("一键配告警", () => {
    const selOpt = store.options && store.selectedIndex >= 0 ? store.options[store.selectedIndex] : null;
    const rawName = store.value && selOpt ? String(selOpt.textContent || "").trim() : "";
    const targetName = rawName.replace(/-(prod|test|dev|staging|uat)$/i, "");
    const kwVal = (lineInput && lineInput.value ? lineInput.value.trim() : "") || input.value.trim();
    const payload = {
      intent: "log_error_burst",
      target_type: "service",
      target_name: targetName,
      keyword: kwVal.slice(0, 80),
      env: activeEnv && activeEnv !== "all" ? activeEnv : "",
      source: "log-search",
    };
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({ type: "obshub-open-alert-wizard", payload }, window.location.origin);
    }
  });
  quickAlertBtn.type = "button";
  quickAlertBtn.style.whiteSpace = "nowrap";
  quickAlertBtn.title = "基于当前日志库与检索关键词一键配置 ERROR 激增告警";
  const actions = append(el("div", "lq-actions"), submit, saveViewBtn, exportBtn);
  function buildQuery() {
    const q = {
      store_id: store.value,
      level: levels.value,
      env: activeEnv,
    };
    // 采集域分类隔离（yxl-0.016-ha-rc.1）：选中非「全部」分类且未指定单库时，透传该分类下全部 store_ids，杜绝串库
    if (!store.value && activeCategory !== "all") {
      const ids = categoryStoreIds(activeCategory);
      if (ids.length) q.store_ids = ids.join(",");
    }
    const envClause = envKqlClause();
    if (mode.value === "query_string") {
      const kql = [envClause, input.value.trim()].filter(Boolean).join(" AND ");
      if (kql) q.query_string = kql;
    } else {
      const labels = [envClause, labelKql().trim()].filter(Boolean).join(" AND ");
      if (labels) q.query_string = labels;
    }
    if (lineText.trim()) q.q = lineText.trim();
    if (since.value) q.start = new Date(since.value).toISOString();
    if (until.value) q.end = new Date(until.value).toISOString();
    return q;
  }
  function resetFilters() {
    activeEnv = defaultEnv;
    activeCategory = "all";
    renderEnvBar();
    renderCatBar();
    renderStoreOptions("");
    store.value = "";
    mode.value = "query_string";
    levels.value = "";
    manualKql = "";
    lineText = "";
    lineInput.value = "";
    labelChips = [
      { id: 1, key: "service_name", op: "=", value: "", field: "" },
    ];
    nextChipId = 2;
    // 优化（yxl-0.020-ha-rc.1）：重置筛选时同步将时间范围恢复为默认 15m 并刷新按钮高亮
    range = DEFAULT_RANGE;
    since.value = "";
    until.value = "";
    markRange();
    syncInputFromLabels();
    renderLabelChips();
    run();
  }
  function saveCurrentView() {
    const q = buildQuery();
    const name = el("input");
    name.required = true;
    name.maxLength = 96;
    name.value = "日志查询 " + new Date().toLocaleString("zh-CN", { hour12: false });
    const save = el("button", "primary", "保存");
    save.type = "submit";
    const dialogForm = append(
      el("form", "stack"),
      labeled("视图名称", name),
      note("保存后可在「保存的检索」中执行；保存的是当前库、时间、Label 和 KQL 条件。"),
      save,
    );
    dialogForm.onsubmit = async (event) => {
      event.preventDefault();
      save.disabled = true;
      try {
        await request("/rd/saved-searches", "POST", { name: name.value.trim(), query: q });
        dialog.close();
        toast("视图已保存");
      } catch (error) {
        showError(error);
      } finally {
        save.disabled = false;
      }
    };
    modal("保存当前视图", dialogForm);
  }
  const RANGE_LABELS = {
    "5m": "最近 5 分钟",
    "15m": "最近 15 分钟",
    "1h": "最近 1 小时",
    "4h": "最近 4 小时",
    "24h": "最近 24 小时",
    "7d": "最近 7 天",
  };
  const pad2 = (n) => String(n).padStart(2, "0");
  function toLocalParts(d) {
    return {
      date: `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`,
      h: d.getHours(),
      m: d.getMinutes(),
      s: d.getSeconds(),
    };
  }
  function parseInputToParts(val, fallbackDate) {
    if (val) {
      const d = new Date(val);
      if (!Number.isNaN(d.getTime())) return toLocalParts(d);
    }
    return toLocalParts(fallbackDate || new Date());
  }
  function partsToValue(p) {
    return `${p.date}T${pad2(p.h)}:${pad2(p.m)}:${pad2(p.s)}`;
  }
  function partsToDisplay(p) {
    return `${p.date} ${pad2(p.h)}:${pad2(p.m)}:${pad2(p.s)}`;
  }

  let customLabel = "";
  const timeTriggerText = el("span", "lq-time-text", RANGE_LABELS[range] || "最近 15 分钟");
  const timeTrigger = el("button", "lq-time-trigger");
  timeTrigger.type = "button";
  timeTrigger.append(
    el("span", "lq-time-ico", "🕒"),
    timeTriggerText,
    el("span", "lq-time-caret", "▾"),
  );
  function formatTimeSummary() {
    if (range && RANGE_LABELS[range]) return RANGE_LABELS[range];
    if (customLabel) return customLabel;
    const fmt = (v) => (v ? v.replace("T", " ").slice(5, 19) : "");
    if (since.value || until.value) {
      return (fmt(since.value) || "不限") + " ~ " + (fmt(until.value) || "现在");
    }
    return "自定义时间";
  }
  function markRange() {
    for (const button of shortcuts.children) {
      const active = button.dataset.range ? button.dataset.range === range : button.dataset.preset === customLabel;
      button.setAttribute("aria-pressed", String(active));
      button.classList.toggle("is-active", active);
    }
    timeTriggerText.textContent = formatTimeSummary();
  }

  // Keep native since/until hidden for full internal compatibility
  since.hidden = true;
  until.hidden = true;

  let draftSince = parseInputToParts(since.value, new Date(Date.now() - 15 * 60000));
  let draftUntil = parseInputToParts(until.value, new Date());
  let activeSlot = "since"; // "since" | "until"

  const sinceDisplay = el("button", "lq-slot-btn is-active");
  sinceDisplay.type = "button";
  const untilDisplay = el("button", "lq-slot-btn");
  untilDisplay.type = "button";

  const dateInput = el("input", "lq-date-input");
  dateInput.type = "date";
  const nowBtn = el("button", "lq-now-btn", "此刻");
  nowBtn.type = "button";

  function buildWheel(count, onPick) {
    const col = el("div", "lq-wheel-col");
    const items = [];
    for (let i = 0; i < count; i++) {
      const b = el("button", "lq-wheel-item", pad2(i));
      b.type = "button";
      b.dataset.val = String(i);
      b.onclick = (ev) => {
        ev.stopPropagation();
        onPick(i);
      };
      col.append(b);
      items.push(b);
    }
    return { col, items };
  }

  function currentDraft() {
    return activeSlot === "since" ? draftSince : draftUntil;
  }

  const hWheel = buildWheel(24, (v) => { currentDraft().h = v; renderWheelUI(false); });
  const mWheel = buildWheel(60, (v) => { currentDraft().m = v; renderWheelUI(false); });
  const sWheel = buildWheel(60, (v) => { currentDraft().s = v; renderWheelUI(false); });

  dateInput.onchange = () => {
    if (dateInput.value) {
      currentDraft().date = dateInput.value;
      renderWheelUI(false);
    }
  };
  nowBtn.onclick = (ev) => {
    ev.stopPropagation();
    const p = toLocalParts(new Date());
    if (activeSlot === "since") draftSince = p;
    else draftUntil = p;
    renderWheelUI(true);
  };

  function renderWheelUI(scrollToSelected) {
    sinceDisplay.replaceChildren(el("small", "", "开始时间"), el("strong", "", partsToDisplay(draftSince)));
    untilDisplay.replaceChildren(el("small", "", "结束时间"), el("strong", "", partsToDisplay(draftUntil)));
    sinceDisplay.classList.toggle("is-active", activeSlot === "since");
    untilDisplay.classList.toggle("is-active", activeSlot === "until");
    const cur = currentDraft();
    dateInput.value = cur.date;
    const syncCol = (wheel, val) => {
      for (const b of wheel.items) {
        const on = Number(b.dataset.val) === val;
        b.classList.toggle("is-selected", on);
        if (on && scrollToSelected) {
          b.scrollIntoView({ block: "center" });
        }
      }
    };
    syncCol(hWheel, cur.h);
    syncCol(mWheel, cur.m);
    syncCol(sWheel, cur.s);
  }

  sinceDisplay.onclick = (ev) => { ev.stopPropagation(); activeSlot = "since"; renderWheelUI(true); };
  untilDisplay.onclick = (ev) => { ev.stopPropagation(); activeSlot = "until"; renderWheelUI(true); };

  const timePopover = el("div", "lq-time-popover");
  const closeTimePopover = () => {
    timePopover.classList.remove("open");
    timeTrigger.setAttribute("aria-expanded", "false");
  };
  for (const label of QUICK_RANGES) {
    const b = btn(RANGE_LABELS[label] || label, () => {
      range = label;
      customLabel = "";
      since.value = "";
      until.value = "";
      markRange();
      closeTimePopover();
      return run();
    });
    b.type = "button";
    b.dataset.range = label;
    shortcuts.append(b);
  }
  const addDayPreset = (title, offsetDays) => {
    const b = btn(title, () => {
      const now = new Date();
      const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() + offsetDays, 0, 0, 0);
      const end = offsetDays === 0
        ? now
        : new Date(now.getFullYear(), now.getMonth(), now.getDate() + offsetDays, 23, 59, 59);
      range = "";
      customLabel = title;
      draftSince = toLocalParts(start);
      draftUntil = toLocalParts(end);
      since.value = partsToValue(draftSince);
      until.value = partsToValue(draftUntil);
      markRange();
      closeTimePopover();
      return run();
    });
    b.type = "button";
    b.dataset.preset = title;
    shortcuts.append(b);
  };
  addDayPreset("今天", 0);
  addDayPreset("昨天", -1);

  const applyCustomTime = btn("应用时间范围", () => {
    range = "";
    customLabel = "";
    since.value = partsToValue(draftSince);
    until.value = partsToValue(draftUntil);
    markRange();
    closeTimePopover();
    return run();
  }, "primary");
  applyCustomTime.type = "button";

  const wheelGrid = append(
    el("div", "lq-wheel-wrap"),
    append(el("div", "lq-wheel-head"), el("span", "", "时"), el("span", "", "分"), el("span", "", "秒")),
    append(el("div", "lq-wheel-cols"), hWheel.col, mWheel.col, sWheel.col),
  );
  const quickCol = append(el("div", "lq-time-quick"), el("div", "lq-time-col-title", "快捷范围"), shortcuts);
  const customCol = append(
    el("div", "lq-time-custom"),
    el("div", "lq-time-col-title", "自定义时间段（点选开始/结束并滚动选时分秒）"),
    append(el("div", "lq-slot-row"), sinceDisplay, untilDisplay),
    append(el("div", "lq-date-row"), dateInput, nowBtn),
    wheelGrid,
    append(el("div", "lq-time-custom-actions"), applyCustomTime),
    since,
    until,
  );
  append(timePopover, quickCol, customCol);
  const timePicker = append(el("div", "lq-time-picker"), timeTrigger, timePopover);
  timeTrigger.onclick = (ev) => {
    ev.stopPropagation();
    const next = !timePopover.classList.contains("open");
    if (next) {
      draftSince = parseInputToParts(since.value, new Date(Date.now() - 15 * 60000));
      draftUntil = parseInputToParts(until.value, new Date());
    }
    timePopover.classList.toggle("open", next);
    timeTrigger.setAttribute("aria-expanded", String(next));
    if (next) requestAnimationFrame(() => renderWheelUI(true));
  };
  document.addEventListener("click", (ev) => {
    if (!timePicker.contains(ev.target)) closeTimePopover();
  });
  markRange();
  // 界面精简：将顶部 5 行压缩为 2 行紧凑工具栏（第 1 行：日志库 + 级别 + 标签筛选 + 重置；第 2 行：关键词 + 时间选择器 + 查询 + 更多）
  const modeField = lqField("检索方式", mode, "默认 KQL");
  modeField.hidden = true;
  store.classList.add("lq-compact-select", "lq-store-select");
  levels.classList.add("lq-compact-select", "lq-level-select");
  const resetBtn = btn("重置", resetFilters, "lq-ghost-btn");
  resetBtn.type = "button";

  // 把原 actions 中的「查询」留在主栏，其余低频按钮（保存视图/导出日志/任务中心）收进「更多 ▾」
  const primaryRunBtn = actions.querySelector("button.primary") || actions.firstElementChild;
  const extraActionBtns = Array.from(actions.children).filter((b) => b !== primaryRunBtn);
  const moreMenu = el("details", "lq-more-menu");
  const moreSummary = el("summary", "lq-more-trigger", "更多 ▾");
  const moreList = el("div", "lq-more-list");
  for (const b of extraActionBtns) {
    b.addEventListener("click", () => { moreMenu.open = false; });
    moreList.append(b);
  }
  if (tasks) {
    const tBtn = btn("任务中心", () => { moreMenu.open = false; navigate(tasks); });
    tBtn.type = "button";
    moreList.append(tBtn);
  }
  append(moreMenu, moreSummary, moreList);
  document.addEventListener("click", (ev) => {
    if (!moreMenu.contains(ev.target)) moreMenu.open = false;
  });

  const compactRow1 = append(
    el("div", "lq-compact-row1"),
    modeField,
    store,
    levels,
    labelBar,
    resetBtn,
  );
  const categoryPanel = append(el("section", "lq-category-panel"), catBar, envBar);
  lineInput.className = "lq-line-input";
  lineInput.placeholder = "输入日志关键词或追踪 ID...";
  input.className = "lq-kql-input";
  const lineBox = append(
    el("div", "lq-line-box"),
    el("span", "lq-line-tag", "关键词"),
    lineInput,
  );
  const kqlBox = append(
    el("div", "lq-kql-box"),
    el("span", "lq-kql-tag", "KQL"),
    input,
  );
  kqlBox.hidden = true;
  const compactRow2 = append(
    el("div", "lq-kql-row lq-compact-row2"),
    lineBox,
    kqlBox,
    timePicker,
    primaryRunBtn,
    quickAlertBtn,
    moreMenu,
  );
  const builder = append(el("div", "lq-builder lq-compact-builder"), compactRow1, compactRow2);
  append(form, builder);
  const correlateMode = initial.get("correlate_mode") || "";
  if (correlateMode) {
    const cTrace = initial.get("correlate_trace") || "";
    const cSvc = initial.get("correlate_svc") || "";
    const cEnv = initial.get("correlate_env") || "";
    const isFallback = correlateMode === "fallback";
    const banner = el("div", "lq-correlate-banner");
    banner.style.cssText = isFallback
      ? "display:flex;align-items:center;justify-content:space-between;gap:12px;padding:8px 12px;margin-bottom:10px;border-radius:8px;font-size:12px;background:rgba(245,158,11,0.12);border:1px solid rgba(245,158,11,0.35);color:#b45309;"
      : "display:flex;align-items:center;justify-content:space-between;gap:12px;padding:8px 12px;margin-bottom:10px;border-radius:8px;font-size:12px;background:rgba(99,102,241,0.10);border:1px solid rgba(99,102,241,0.30);color:#4338ca;";
    const msgText = isFallback
      ? `调用链关联降级：未采集到 TraceID「${cTrace}」的日志，已自动切换为服务「${cSvc || "未知"}」（${cEnv || "test"}）+ 对应时间窗检索`
      : `调用链精确关联：已按 TraceID「${cTrace}」匹配相关日志`;
    const closeBanner = btn("✕", () => banner.remove());
    closeBanner.type = "button";
    closeBanner.style.cssText = "background:none;border:none;cursor:pointer;font-size:12px;padding:2px 6px;color:inherit;";
    append(banner, el("span", "", msgText), closeBanner);
    append(root, categoryPanel, form, banner, results);
  } else {
    append(root, categoryPanel, form, results);
  }
  area.append(root);

  function renderResultStatus(extra = "", state = "") {
    if (!resultStatus) return;
    const done = loadedItems.length >= totalCount;
    const parts = [
      el(
        "span",
        "lq-scroll-text",
        extra ||
          (done
            ? "已显示全部 " + num(loadedItems.length) + " 条"
            : "已加载 " + num(loadedItems.length) + " / " + num(totalCount) + " 条 · 继续下滑加载"),
      ),
    ];
    if (resultBackend)
      parts.push(el("span", "", "查询来源 · " + resultBackend));
    if (loadedItems.length)
      parts.push(
        btn("导出已加载 JSON", () =>
          jsonDownload("search-results.json", {
            total: totalCount,
            items: loadedItems,
          }),
        ),
      );
    if (state === "error") parts.push(btn("重试", loadMore));
    resultStatus.dataset.state = state || (done ? "done" : "more");
    resultStatus.replaceChildren(...parts);
  }

  let autoFillPages = 0;

  function onResultScroll(ev) {
    if (
      !resultList ||
      loadingMore ||
      !resultQuery ||
      loadedItems.length >= totalCount ||
      resultStatus?.dataset.state === "error"
    )
      return;
    // 防暴走护栏：iframe 隐藏（display: none）或容器高度为 0 时绝不触发自动分页请求风暴
    if (
      document.hidden ||
      !resultList.offsetParent ||
      resultList.clientHeight <= 0 ||
      resultList.scrollHeight <= 0
    )
      return;
    const isUserScroll = Boolean(ev && ev.type === "scroll");
    if (isUserScroll) autoFillPages = 0;
    else if (autoFillPages >= 1) return;
    const remaining =
      resultList.scrollHeight - resultList.scrollTop - resultList.clientHeight;
    if (remaining <= 300) {
      if (!isUserScroll) autoFillPages += 1;
      void loadMore();
    }
  }

  async function loadMore() {
    if (
      !resultList ||
      !resultQuery ||
      loadingMore ||
      loadedItems.length >= totalCount
    )
      return;
    const id = seq;
    loadingMore = true;
    renderResultStatus("正在加载更多…", "loading");
    try {
      const d = await request(
        queryURL(p.url, {
          ...resultQuery,
          limit: size,
          offset: loadedItems.length,
        }),
      );
      if (id !== seq || pageTicket !== ticket || !resultList) return;
      const items = d.items || [];
      if (items.length) logResultCards(items, resultText, resultList, { showEnv: resultQuery?.env === "all" });
      loadedItems.push(...items);
      const nextTotal = Number(d.total);
      totalCount = Number.isFinite(nextTotal)
        ? Math.max(loadedItems.length, nextTotal)
        : loadedItems.length;
      if (!items.length) totalCount = loadedItems.length;
      loadingMore = false;
      renderResultStatus();
      requestAnimationFrame(() => onResultScroll(null));
    } catch (e) {
      if (id !== seq) return;
      loadingMore = false;
      renderResultStatus("加载更多失败：" + e.message, "error");
    }
  }

  async function run() {
    const id = ++seq;
    const isCurrent = () => id === seq && pageTicket === ticket;
    applied = null;
    exportBtn.disabled = true;
    resultQuery = null;
    resultList = null;
    resultStatus = null;
    resultBackend = "";
    resultText = "";
    loadedItems = [];
    totalCount = 0;
    loadingMore = false;
    autoFillPages = 0;
    if (range) {
      const now = new Date(),
        minutes = recent.find(([k]) => k === range)[1];
      since.value = localDateInput(new Date(now.getTime() - minutes * 60000));
      until.value = localDateInput(now);
    }
    const q = buildQuery();
    if (q.start && q.end && q.start > q.end) {
      results.replaceChildren(message("开始时间应早于结束时间"));
      return;
    }
    // 空采集域分类（如当前无指标告警日志库）直接拦截渲染空态，绝不退化为全库查询
    if (!store.value && activeCategory !== "all" && !categoryStoreIds(activeCategory).length) {
      const catLabel = STORE_CATS.find((cat) => cat.id === activeCategory)?.label || "当前分类";
      results.replaceChildren(
        append(
          el("section", "log-found lq-result-panel"),
          logKpis([
            ["匹配记录", "0", catLabel],
            ["查询耗时", "0 ms", "空分类拦截"],
            ["时间范围", range || "自定义", (q.start ? timestamp(q.start) : "最早") + " — " + (q.end ? timestamp(q.end) : "现在")],
            ["数据链路", "Elasticsearch", "0 个日志库"],
          ]),
          note(catLabel + " 下暂无日志库，请先在「日志管理 → 日志库」中创建对应日志库。"),
        ),
      );
      return;
    }
    history.replaceState({}, "", queryURL(uri(p), { ...q, range }));
    results.replaceChildren(note("正在查询…"));
    const startedAt = performance.now();
    try {
      const rowsRequest = request(queryURL(p.url, { ...q, limit: size, offset: 0 }));
      const spanMinutes = q.start && q.end
        ? (new Date(q.end) - new Date(q.start)) / 60000
        : 60;
      const histogramBucket = spanMinutes <= 120 ? "minute" : spanMinutes > 2880 ? "day" : "hour";
      // 优化（yxl-0.019-ha-rc.1）：直方图携带浏览器 IANA 时区请求分桶，使时间分布与筛选框、日志时间保持一致
      const histTz = browserTimeZone();
      const trend = request(
        queryURL("/rd/search/histogram", { ...q, bucket: histogramBucket, tz: histTz }),
      ).catch(() => null);
      const inventory = request(
        queryURL("/rd/search/facets", { ...q, limit: 200 }),
      ).catch(() => null);
      const d = await rowsRequest;
      if (!isCurrent()) return;
      const elapsedMs = Math.round(performance.now() - startedAt);
      applied = { ...q };
      exportBtn.disabled = !d.total;
      const chartStatus = note("正在读取时间分布…");
      const histTitle = el("h3", "", "匹配记录时间分布 · " + timeZoneBadge(histTz));
      const hist = append(
        el("section", "log-hist lq-panel"),
        histTitle,
        chartStatus,
      );
      const fieldsStatus = append(el("aside", "log-facets"), note("正在读取字段分布…"));
      const backendName = d.query_backend === "sqlite-shadow"
        ? { matched: "SQLite / ES 一致", different: "SQLite / ES 有差异", unavailable: "SQLite / ES 不可用" }[d.shadow_status] || "SQLite / ES"
        : { elasticsearch: "Elasticsearch", "sqlite-advanced": "SQLite 高级条件", "sqlite-long-text": "SQLite 长文本", "sqlite-large-page": "SQLite 大结果页" }[d.query_backend] || "自动";
      const body = el("section", "log-found lq-result-panel");
      const text =
        q.q ||
        (manualKql && /^[\p{L}\p{N}_./-]+$/u.test(manualKql)
          ? manualKql
          : "");
      const envBadgeText = isSharedPlatformScope()
        ? "跨环境共享库"
        : envLabelText(activeEnv);
      const scopeLabel = (store.value
        ? store.options[store.selectedIndex]?.text || "当前日志库"
        : activeCategory === "all"
          ? "全部可见日志库"
          : STORE_CATS.find((cat) => cat.id === activeCategory)?.label || "全部可见日志库") + " · " + envBadgeText;
      const activeLabels = labelChips.filter((chip) => chip.value.trim()).length;
      resultQuery = { ...q };
      resultBackend = backendName;
      resultText = text;
      loadedItems = [...(d.items || [])];
      totalCount = Number(d.total) || 0;
      resultList = el("div", "lq-result-list");
      logResultCards(loadedItems, resultText, resultList, { showEnv: activeEnv === "all" });
      // 优化（yxl-0.020-ha-rc.1）：空结果时提供一键扩大时间范围按钮，减少因默认短窗口无数据误判为采集异常
      if (!loadedItems.length) {
        const curMinutes = range
          ? (recent.find(([k]) => k === range)?.[1] || 0)
          : Math.round(spanMinutes);
        const wider = QUICK_RANGES.filter((label) => {
          const mins = recent.find(([k]) => k === label)?.[1] || 0;
          return mins > curMinutes;
        });
        if (wider.length) {
          const hint = el("div", "lq-empty-hint");
          // v0.4.21: 若查询起始日期早于所选日志库实际保留边界，明确提示最早可查时间
          const targetStores = storeId
            ? stores.filter((s) => String(s.id) === String(storeId))
            : stores;
          const earliestDates = targetStores.map((s) => s.earliest_date).filter(Boolean).sort();
          const retDaysList = targetStores.map((s) => s.retention_days).filter((v) => v != null);
          const earliestBound = earliestDates.length ? earliestDates[0] : "";
          const startDay = q.start ? String(q.start).slice(0, 10) : "";
          const outOfRetention = Boolean(earliestBound && startDay && startDay < earliestBound);
          const retNote = outOfRetention
            ? "所选时间早于当前实际保留边界（最早可查：" + earliestBound + (retDaysList.length ? "，保留约 " + Math.max(...retDaysList) + " 天" : "") + "）；"
            : "";
          hint.append(
            el(
              "span",
              "lq-empty-hint-text",
              retNote + "当前时间范围（" + (range || "自定义") + "）内暂无日志，可尝试扩大范围：",
            ),
          );
          const expandActions = el("div", "lq-empty-actions");
          for (const targetRange of wider) {
            const eb = btn(
              "近 " + targetRange,
              () => {
                range = targetRange;
                markRange();
                return run();
              },
              "lq-empty-expand",
            );
            expandActions.append(eb);
          }
          hint.append(expandActions);
          resultList.append(hint);
        }
      }
      resultList.addEventListener("scroll", onResultScroll, { passive: true });
      resultStatus = el("div", "lq-scroll-status");
      resultStatus.setAttribute("aria-live", "polite");
      const kpis = logKpis([
        ["匹配记录", num(d.total) + (d.total_relation === "gte" ? "+" : ""), scopeLabel],
        ["查询耗时", elapsedMs + " ms", "结果页查询"],
        ["时间范围", range || "自定义", (q.start ? timestamp(q.start) : "最早") + " — " + (q.end ? timestamp(q.end) : "现在")],
        ["数据链路", backendName, activeLabels + " 个 Label"],
      ]);
      append(
        body,
        append(
          el("div", "lq-result-head"),
          el("h2", "log-list-title", "查询结果"),
          el("span", "lq-result-scope", "库范围 · " + scopeLabel),
        ),
        resultList,
        resultStatus,
      );
      results.replaceChildren(
        kpis,
        hist,
        append(
          el("div", "log-lower"),
          fieldsStatus,
          body,
        ),
      );
      renderResultStatus();
      requestAnimationFrame(() => onResultScroll(null));
      trend.then((data) => {
        if (!isCurrent()) return;
        const resolvedTz = data?.timezone || histTz;
        histTitle.textContent = "匹配记录时间分布 · " + timeZoneBadge(resolvedTz);
        chartStatus.replaceWith(data
          ? bars(
              data.items.slice(-(histogramBucket === "minute" ? 120 : histogramBucket === "hour" ? 48 : 60)),
              " 条",
              { bucket: data.bucket || histogramBucket, timeZone: resolvedTz },
            )
          : message("时间分布暂时无法读取"));
      });
      inventory.then((data) => {
        if (isCurrent()) fieldsStatus.replaceWith(logFields(data));
      });
    } catch (e) {
      if (isCurrent()) results.replaceChildren(message(e.message));
    }
  }
  form.onsubmit = (ev) => {
    ev.preventDefault();
    run();
  };
  if (initial.get("defer") === "1") {
    results.replaceChildren(
      note("日志查询框架已就绪，点击「查询」或切换至日志查询页面后自动加载最新日志。"),
    );
  } else {
    void run();
  }
}

async function tracePage(area, p) {
  const form = el("form", "filters"),
    res = el("div"),
    initial = new URLSearchParams(location.search);
  const key = "trace_id",
    txt = el("input");
  txt.name = key;
  txt.value = initial.get(key) || "";
  txt.placeholder = "输入完整业务追踪 ID";
  const stores = await request("/rd/stores").catch(() => ({ items: [] }));
  const st = select(
    (stores.items || []).map((s) => ({ value: s.id, name: s.name })),
    "所有可见日志库",
  );
  st.value = initial.get("store_id") || "";
  const levels = select(
    ["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"].map((k) => ({
      name: k,
      value: k,
    })),
    "所有级别",
  );
  levels.value = initial.get("level") || "";
  const since = el("input"),
    until = el("input");
  since.type = until.type = "datetime-local";
  const toLocal = (d) =>
    new Date(d.getTime() - d.getTimezoneOffset() * 60000)
      .toISOString()
      .slice(0, 16);
  const hasStart = Boolean(initial.get("start")),
    hasEnd = Boolean(initial.get("end"));
  if (!hasStart && !hasEnd) {
    const now = Date.now();
    since.value = toLocal(new Date(now - 86400e3));
    until.value = toLocal(new Date(now));
  } else {
    for (const [key, entry] of [
      ["start", since],
      ["end", until],
    ])
      if (initial.get(key)) {
        const d = new Date(initial.get(key));
        if (Number.isFinite(d.getTime())) entry.value = toLocal(d);
      }
  }
  const submit = el("button", "primary", "关联查询");
  submit.type = "submit";
  append(
    form,
    labeled("追踪 ID", txt),
    labeled("日志库", st),
    labeled("级别", levels),
    labeled("开始时间", since),
    labeled("结束时间", until),
    submit,
  );
  append(
    area,
    panel("追踪条件", form),
    res,
  );
  let offset = Math.max(0, Number(initial.get("offset")) || 0),
    seq = 0;
  const limit = 50;
  async function run() {
    const seqId = ++seq;
    if (!txt.value.trim()) {
      res.replaceChildren(note("输入业务追踪 ID 后可以按时间查看相关日志。"));
      return;
    }
    const q = {
      [key]: txt.value.trim(),
      store_id: st.value,
      level: levels.value,
      limit,
      offset,
    };
    if (since.value) q.start = new Date(since.value).toISOString();
    if (until.value) q.end = new Date(until.value).toISOString();
    if (q.start && q.end && q.start > q.end) {
      res.replaceChildren(message("开始时间应早于结束时间"));
      return;
    }
    const clean = { ...q };
    delete clean.limit;
    if (!offset) delete clean.offset;
    history.replaceState({}, "", queryURL(uri(p), clean));
    res.replaceChildren(note("正在查询…"));
    try {
      const d = await request(queryURL(p.url, q));
      if (seqId !== seq) return;
      const pg = append(
        el("div", "pager"),
        el("strong", "", num(d.total) + " 条匹配"),
        btn("上一页", () => {
          offset = Math.max(0, offset - limit);
          return run();
        }),
        btn("下一页", () => {
          offset += limit;
          return run();
        }),
        btn("导出本页 JSON", () =>
          jsonDownload("trace.json", d),
        ),
        btn("耗时瀑布图 ↗", () => {
          const id = txt.value.trim();
          if (window.parent && window.parent !== window) {
            window.parent.postMessage({ type: "obshub-open-trace", traceId: id }, window.location.origin);
          } else {
            window.open("/jaeger/trace/" + encodeURIComponent(id), "_blank");
          }
        }),
      );
      pg.children[1].disabled = offset === 0;
      pg.children[2].disabled = offset + limit >= d.total;
      const hops = new Map();
      for (const row of d.items || []) {
        const svc = (row.fields && (row.fields.service_name || row.fields.service)) || row.store_name || "unknown";
        const ms = Date.parse(row.ts);
        const cur = hops.get(svc) || { count: 0, err: 0, min: ms, max: ms };
        cur.count += 1;
        if (row.level === "ERROR" || row.level === "FATAL") cur.err += 1;
        if (Number.isFinite(ms)) {
          if (!Number.isFinite(cur.min) || ms < cur.min) cur.min = ms;
          if (!Number.isFinite(cur.max) || ms > cur.max) cur.max = ms;
        }
        hops.set(svc, cur);
      }
      const summary = el("div", "filters");
      for (const [svc, s] of hops.entries()) {
        const span = Number.isFinite(s.min) && Number.isFinite(s.max) ? ` · ${Math.max(0, s.max - s.min)}ms` : "";
        const tag = el("span", "lq-tag " + (s.err ? "lq-level-critical" : "lq-tag-service"), `${svc} (${s.count}${span}${s.err ? ` · ${s.err} ERR` : ""})`);
        summary.append(tag);
      }
      const results = table(
        d.items || [],
        ["ts", "store_name", "level", "message", "trace_id"],
        eventDetails,
      );
      res.replaceChildren(panel("查询结果", pg, ...(hops.size ? [summary] : []), results));
    } catch (e) {
      res.replaceChildren(message(e.message));
    }
  }
  form.onsubmit = (e) => {
    e.preventDefault();
    offset = 0;
    run();
  };
  await run();
}
function aggregationView(data) {
  const obj = el("div"),
    items = data.items || [],
    max = Math.max(1, ...items.map((x) => Number(x.value) || 0));
  if (!items.length) return note("暂无匹配数据");
  for (const row of items.slice(0, 12)) {
    const val = Number(row.value),
      i = el("i");
    i.style.width = (100 * Math.max(0, val || 0)) / max + "%";
    append(
      obj,
      append(
        el("div", "dist"),
        append(
          el("header"),
          el(
            "span",
            "",
            Object.values(row.dimensions || {}).join(" · ") || "合计",
          ),
          el("b", "mono", pretty(row.value)),
        ),
        append(el("div", "track"), i),
      ),
    );
  }
  obj.append(table(items, ["dimensions", "value", "count"]));
  return obj;
}
async function queryPage(area, p) {
  const f = el("form", "panel"),
    editor = el("textarea", "querybox"),
    out = el("div");
  editor.setAttribute("aria-label", "聚合查询 JSON");
  editor.value = JSON.stringify(
    { group_by: ["level"], metric: "count", limit: 25 },
    null,
    2,
  );
  const submit = el("button", "primary", "执行查询");
  submit.type = "submit";
  const controls = append(el("div", "toolbar"), submit);
  append(
    f,
    el("h2", "", "聚合查询"),
    labeled("查询条件（JSON）", editor),
    controls,
  );
  async function run() {
    submit.disabled = true;
    try {
      const q = JSON.parse(editor.value),
        result = await request(p.url, "POST", q);
      out.replaceChildren(
        panel(
          "聚合结果",
          aggregationView(result),
          btn("下载 JSON", () => jsonDownload("aggregate.json", result)),
        ),
      );
    } catch (e) {
      out.replaceChildren(message(e.message));
    } finally {
      submit.disabled = false;
    }
  }
  f.onsubmit = (e) => {
    e.preventDefault();
    run();
  };
  append(area, f, out);
  await run();
}
async function metricsPage(area, p, activeAgent = null) {
  const agents = activeAgent ? {items:[activeAgent]} : await request("/rd/agents");
  const choices = select(
      (agents.items || []).map((a) => ({ value: a.id, name: a.name })),
      null,
    ),
    out = el("div");
  const selected = new URLSearchParams(location.search).get("agent_id");
  if (selected) choices.value = selected;
  let liveConfig={};
  const windows = select([{name:"默认配置",value:""},{name:"近 5 分钟",value:"5"},{name:"近 1 小时",value:"60"},{name:"近 6 小时",value:"360"},{name:"近 12 小时",value:"720"},{name:"近 24 小时",value:"1440"},{name:"自定义",value:"custom"}], null);
  const controls=append(el("div","toolbar"),activeAgent?null:labeled("Agent",choices),labeled("时间范围",windows));
  const [fromLabel,fromInput]=field("监控开始时间","datetime-local");
  const [endLabel,endInput]=field("监控结束时间","datetime-local");
  const localValue=d=>new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16);
  fromInput.value=localValue(new Date(Date.now()-3600000));endInput.value=localValue(new Date());
  const rangeBar=append(el("div","toolbar"),fromLabel,endLabel,btn("应用时间范围",refresh));
  rangeBar.hidden=true;
  controls.append(rangeBar,btn("刷新指标",refresh));
  for (const a of p.actions || []) {
    if(a.method==="POST" && (!a.admin || user.role==="admin")) controls.append(btn(a.label,()=>actionForm(a,{...liveConfig,agent_id:Number(choices.value)})));
  }
  append(area, panel("主机指标",controls), out);
  async function refresh() {
    if (!choices.value) {
      out.replaceChildren(note("尚无可选择的 Agent"));
      return;
    }
    try {
      const query={agent_id:choices.value};
      if(windows.value==="custom"){
        const from=Math.floor(new Date(fromInput.value).getTime()/1000),to=Math.floor(new Date(endInput.value).getTime()/1000);
        if(!Number.isFinite(from)||!Number.isFinite(to)||from>to||to-from>7*86400||to>Date.now()/1000)
          throw Error("请选择过去的时间段，跨度最长 7 天");
        Object.assign(query,{from,to});
      }else if(windows.value)query.window_min=windows.value;
      const [d,processes,cfg] = await Promise.all([request(queryURL(p.url,query)),request(queryURL("/rd/processes",query)).catch(()=>({items:[]})), request(queryURL("/rd/monitor-config",{agent_id:choices.value})).catch(()=>({}))]);
      liveConfig=cfg;
      const items = d.items || [];
      if (!items.length) {
        out.replaceChildren(note("尚无心跳指标"));
        return;
      }
      const last = items.at(-1),
        cards = el("div", "metrics");
      for (const [key, label] of [
        ["cpu_percent", "CPU 使用率"],
        ["memory_percent", "内存使用率"],
        ["disk_percent", "磁盘使用率"],
        ["load1", "一分钟负载"],
      ])
        append(
          cards,
          append(
            el("div", "metric"),
            el("span", "", label),
            el(
              "b",
              "",
              last[key] == null
                ? "—"
                : String(last[key]) + (key === "load1" ? "" : "%"),
            ),
          ),
        );
      const measures = [
          "cpu_percent",
          "memory_percent",
          "disk_percent",
          "load1",
        ],
        head = ["CPU", "内存", "磁盘", "负载"],
        charts = el("div", "grid2");
      measures.forEach((key, i) => charts.append(opMetricChart(items,key,head[i],i===3?"":"%",d)));
      out.replaceChildren(
        cards,
        charts,
        panel("当前监控配置",pairs({"心跳周期":cfg.interval_sec?cfg.interval_sec+" 秒":"使用采集器本机间隔","目标日志库":cfg.store_id||"仅保存监控采样","默认图表时间范围":(cfg.window_min||60)+" 分钟","最新采样":timestamp(last.ts)})),
        panel("心跳采样", table([...items].reverse(), ["ts", ...measures])),
        panel("最近进程快照",note(processes.ts?timestamp(processes.ts):"暂无进程采样"),table(processes.items||[],["pid","name","cpu_percent","rss_kb"])),
      );
    } catch (e) {
      out.replaceChildren(message(e.message));
    }
  }
  choices.onchange = refresh;
  windows.onchange = ()=>{rangeBar.hidden=windows.value!=="custom";if(rangeBar.hidden)refresh();};
  await refresh();
}
async function chatPage(area, page) {
  const [setup, history, sessions, stores] = await Promise.all([
    request("/rd/ai-config"),
    request("/rd/chat"),request("/rd/conversations"),operationItems("stores"),
  ]);
  const params = new URLSearchParams(location.search),
    modes = [
      { name: "按问题选择数据", value: "auto" },
      { name: "近一小时错误", value: "hour-errors" },
      { name: "七天趋势与告警", value: "weekly" },
      { name: "近 24 小时概览", value: "daily" },
      { name: "Top 来源", value: "top-sources" },
      { name: "今日告警来源排名", value: "today-alert-sources" },
      { name: "单条日志", value: "event" },
      { name: "单条脱敏 HTTP 日志", value: "redacted-event" },
      { name: "告警证据", value: "incident" },
    ];
  const form = el("form", "panel"),
    input = el("textarea", "wide"),
    mode = select(modes, null),
    out = el("section"),
    thread = el("section"),
    consent = el("input");
  mode.value = modes.some((x) => x.value === params.get("mode"))
    ? params.get("mode")
    : "daily";
  consent.type = "checkbox";
  const [idLabel, idInput] = field(
    "记录编号",
    "number",
    params.get("id") || "",
  );
  idInput.min = "1";
  const source = select(stores.map(r=>({value:r.id,name:r.name})),"全部可见库");
  const conversation = select((sessions.items || []).map(item=>({name:item.title+" · "+item.model,value:String(item.id)})),"独立提问");
  let historyRows=history.items || [];
  conversation.onchange=()=>{
    const chosen=(sessions.items || []).find(item=>String(item.id)===conversation.value);
    if (chosen && !Array.from(source.options).some(o=>o.value===String(chosen.store_id)))
      source.add(new Option("日志库 #"+chosen.store_id,String(chosen.store_id)));
    source.value=chosen?chosen.store_id:"";source.disabled=Boolean(chosen);
    for (const button of side.querySelectorAll("[data-conversation]"))
      button.setAttribute("aria-pressed",String(button.dataset.conversation===conversation.value));
    showHistory(historyRows.filter(x=>!chosen || x.conversation_id===chosen.id));
  };
  const refreshFields = () => {
    idLabel.hidden = !["event", "redacted-event", "incident"].includes(mode.value);
    idInput.required = !idLabel.hidden;
    idLabel.firstChild.textContent =
      mode.value === "incident" ? "告警编号" : "日志编号";
  };
  mode.onchange = refreshFields;
  refreshFields();
  input.placeholder = "可选：说明希望模型重点分析的问题";
  const send = el("button", "primary", "开始分析");
  send.type = "submit";
  send.disabled = !setup.configured;
  const consentField = labeled(
    "允许本次向已配置的外部模型发送这些可见日志信息",
    consent,
  );
  consentField.hidden = setup.local_only;
  const controls = el("div","toolbar"), side = el("aside","op-conversation-side"), quick=el("div","op-quick");
  for (const action of page.actions || []) {
    if (action.admin && user.role !== "admin") continue;
    const open = () => {
      if (action.path==="/rd/conversations" && action.method==="POST" && stores.length) {
        const fields=action.fields.map(f=>f.key==="store_id"?opChoice("store_id","数据源",stores):f);
        actionForm({...action,fields},{store_id:source.value || stores[0].id,model:setup.model});
        return;
      }
      actionForm(action,action.method==="POST"?{...setup,enabled:!!setup.enabled}: {});
      if(action.path==="/rd/ai-config" && action.method==="POST")dialogBody.querySelector("form")?.classList.add("op-model-settings");
    };
    const isNew=action.path==="/rd/conversations" && action.method==="POST";
    (isNew?side:controls).append(btn(action.label,open,isNew?"primary":""));
  }
  if (user.role === "admin" && user.scope === "all") {
    controls.append(btn("云模型部署检查", async () => {
      const result = await request("/rd/ai-config?readiness=1");
      modal("云模型部署检查", table(result.items.map(v => ({
        "提供方":v.provider,"HTTPS 端点":v.endpoint,"密钥文件":v.credential,
        "部署参数":v.configured?"已配置":"待补齐"
      }))), note("此检查只检查部署参数。发起一次获准的分析后，可在对应回答下查阅服务端回执。"));
    }));
  }
  for (const item of [{id:"",title:"独立提问"},...(sessions.items || [])]) {
    const button=btn(item.title,()=>{conversation.value=String(item.id);conversation.onchange();});
    button.dataset.conversation=String(item.id);button.setAttribute("aria-pressed",String(item.id)===""?"true":"false");side.append(button);
  }
  for(const [choice,text] of [["weekly","统计最近七天每天的日志总量"],["hour-errors","查找最近一小时的错误日志"],["today-alert-sources","分析今天告警最多的五个来源"]]){
    quick.append(btn(text,()=>{mode.value=choice;refreshFields();input.value=text;input.focus();}));
  }
  append(
    form,
    append(el("div","toolbar"),el("h2","","日志分析"),opBadge("只读模式",true)),
    note(
      (setup.local_only ? "本地 Ollama" : "兼容模型服务") +
        " · " +
        setup.model +
        " · " +
        (setup.configured ? (setup.local_only ? "可用" : "已配置") : "尚未就绪"),
    ),
    controls,
    append(
      el("div", "filters"),
      labeled("会话", conversation),
      labeled("数据范围", mode),
      labeled("数据源", source),
      idLabel,
    ),
    quick,
    labeled("运维问题", input),
    consentField,
    send,
  );
  function showHistory(items) {
    thread.replaceChildren();
    for (const item of items) {
      thread.append(
        panel(
          item.question || "历史分析",
          note(
            (modes.find((x) => x.value === item.mode)?.name || "分析") +
              " · " +
              timestamp(item.ts),
          ),
          el("p", "", item.answer || ""),
          item.provider_receipt ? append(el("details"),el("summary","","服务端回执"),
            pairs({"配置提供方":item.provider_receipt.provider,"HTTP 状态":item.provider_receipt.http_status,
              "请求模型":item.provider_receipt.requested_model,"返回模型":item.provider_receipt.returned_model,
              "接口主机":item.provider_receipt.endpoint_host,"请求编号":item.provider_receipt.request_id,
              "请求编号响应头":item.provider_receipt.request_id_header,"响应编号":item.provider_receipt.response_id,
              ...(item.provider_receipt.litellm_call_id?{"LiteLLM 调用编号":item.provider_receipt.litellm_call_id}:{}),
              ...(item.provider_receipt.litellm_model_id?{"LiteLLM 部署编号":item.provider_receipt.litellm_model_id}:{}),
              ...(item.provider_receipt.upstream_request_id?{"网关返回的上游请求编号":item.provider_receipt.upstream_request_id}:{})})) : null,
        ),
      );
    }
    if (!items.length) thread.append(note("暂无历史分析"));
  }
  showHistory(history.items || []);
  form.onsubmit = async (e) => {
    e.preventDefault();
    send.disabled = true;
    out.replaceChildren(note("正在读取允许范围内的数据并等待模型返回…"));
    try {
      if (!setup.local_only && !consent.checked)
        throw Error("请先确认是否允许这次外部模型调用");
      const body = {
        mode: mode.value,
        question: input.value.trim() || "根据观测数据总结情况，说明判断依据。",
        allow_external: !setup.local_only && consent.checked,
      };
      if (source.value) body.store_id = Number(source.value);
      if(conversation.value) body.conversation_id=Number(conversation.value);
      if (["event","redacted-event"].includes(mode.value)) body.event_id = Number(idInput.value);
      if (mode.value === "incident") body.incident_id = Number(idInput.value);
      const d = await request("/rd/chat", "POST", body);
      out.replaceChildren(panel("本次分析依据", pairs(d.facts)));
      if (d.warning) out.prepend(message(d.warning));
      historyRows=(await request("/rd/chat")).items || [d];
      conversation.onchange();
    } catch (err) {
      out.replaceChildren(message(err.message));
      const receipt=err.data?.provider_receipt;
      if (receipt) out.append(panel("模型调用回执",pairs({"接口主机":receipt.endpoint_host,
        "请求模型":receipt.requested_model,"HTTP 状态":receipt.http_status,
        "请求编号":receipt.request_id,"请求编号响应头":receipt.request_id_header,
        ...(receipt.litellm_call_id?{"LiteLLM 调用编号":receipt.litellm_call_id}:{}),
        ...(receipt.litellm_model_id?{"LiteLLM 部署编号":receipt.litellm_model_id}:{}),
        ...(receipt.upstream_request_id?{"网关返回的上游请求编号":receipt.upstream_request_id}:{}),
        "接口错误码":receipt.error_code,"连接错误":receipt.transport_error})));
    } finally {
      send.disabled = !setup.configured;
    }
  };
  append(area,append(el("div","op-conversation-grid"),side,append(el("div"),form,out,thread)));
}
const roleProfilesPath = "/rd/system/role-profiles";
const roleScopes = [
  { name: "本人", value: "self" },
  { name: "本部门", value: "department" },
  { name: "全部", value: "all" },
];
function roleScopeLabel(scope) {
  return roleScopes.find((option) => option.value === scope)?.name || scope;
}

async function assignRoleProfiles(profiles, preferredProfileId) {
  const [available, data] = await Promise.all([
    profiles ?? request(roleProfilesPath).then((result) => result.items || []),
    request("/rd/system/users"),
  ]);
  const accounts = new Map(
    (data.items || [])
      .filter((account) => account.username !== user.username && account.enabled)
      .map((account) => [account.username, account]),
  );
  const active = available.filter((profile) => profile.active);
  const title = "分配自定义角色";
  if (!active.length || !accounts.size) {
    modal(title, note(active.length ? "没有可分配的其他启用账号。" : "请先创建或启用一个自定义角色。"));
    return;
  }
  const who = select(
    [...accounts.keys()].map((username) => ({ name: username, value: username })),
    "选择账号",
  );
  who.required = true;
  const roles = el("fieldset", "role-options");
  roles.append(el("legend", "", "角色（可多选）"));
  const notice = note("");
  const save = el("button", "primary", "确认分配");
  save.type = "submit";
  const choices = active.map((profile) => {
    const checkbox = el("input");
    checkbox.type = "checkbox";
    roles.append(append(
      el("label", "role-check"), checkbox,
      el("span", "", profile.name + " · " + roleScopeLabel(profile.scope)),
    ));
    return { id: profile.id, checkbox };
  });
  function updateSubmit() {
    save.disabled = !who.value || !choices.some(({ checkbox }) => checkbox.checked);
  }
  function selectAccount() {
    const account = accounts.get(who.value);
    const assigned = new Set(account?.profile_ids || []);
    for (const { id, checkbox } of choices) {
      checkbox.checked = !!account && (assigned.has(id) || id === preferredProfileId);
    }
    const inactive = available.filter((profile) => !profile.active && assigned.has(profile.id));
    const reminders = [];
    if (account?.role === "admin") reminders.push("分配后，该账号将改为分析员。");
    if (inactive.length)
      reminders.push("保存时会移除已停用的角色：" + inactive.map((profile) => profile.name).join("、") + "。");
    notice.textContent = reminders.join(" ");
    notice.hidden = !reminders.length;
    roles.disabled = !account;
    updateSubmit();
  }
  who.addEventListener("change", selectAccount);
  roles.addEventListener("change", updateSubmit);
  selectAccount();

  const form = append(
    el("form", "stack"),
    note("所选角色的页面权限合并，仍受全局菜单设置限制。数据范围取最宽。保存将替换现有自定义角色。共享会话模式下，该账号需要重新登录。"),
    labeled("目标账号", who),
    roles,
    notice,
    save,
  );
  form.onsubmit = async (event) => {
    event.preventDefault();
    const username = who.value;
    const profileIds = choices.filter(({ checkbox }) => checkbox.checked).map(({ id }) => id);
    if (!accounts.has(username) || !profileIds.length || save.disabled) return;
    save.disabled = who.disabled = roles.disabled = true;
    try {
      await request(roleProfilesPath + "/assign", "POST", { username, profile_ids: profileIds });
      dialog.close();
      toast("角色已分配");
      await showPage();
    } catch (error) {
      showError(error);
    } finally {
      who.disabled = roles.disabled = false;
      updateSubmit();
    }
  };
  modal(title, form);
}

async function rolePage(area, page) {
  const url = roleProfilesPath;
  const profiles = (await request(url)).items || [];
  await generic(area, {
    ...page,
    actions: (page.actions || []).filter((a) => !a.path.startsWith(url)),
  });
  const allowed = pages.filter((p) => !p.admin);
  function edit(profile) {
    const form = el("form", "stack"),
      name = el("input"),
      scope = select(roleScopes, null),
      active = el("input");
    const checks = el("div", "role-groups"),
      chosen = new Set(profile?.pages || []);
    name.required = true;
    name.maxLength = 96;
    name.value = profile?.name || "";
    scope.value = profile?.scope || "self";
    active.type = "checkbox";
    active.checked = profile ? !!profile.active : true;
    const groups = new Map();
    for (const p of allowed) {
      if (!groups.has(p.group)) {
        const box = el("fieldset", "role-options");
        box.append(el("legend", "", p.group));
        groups.set(p.group, box);
        checks.append(box);
      }
      const cb = el("input");
      cb.type = "checkbox";
      cb.value = p.id;
      cb.checked = chosen.has(p.id);
      groups
        .get(p.group)
        .append(append(el("label", "role-check"), cb, el("span", "", p.title)));
    }
    const save = el("button", "primary", "保存角色");
    save.type = "submit";
    append(
      form,
      labeled("角色名称", name),
      labeled("可访问的数据范围", scope),
      labeled("启用角色", active),
      checks,
      save,
    );
    form.onsubmit = async (e) => {
      e.preventDefault();
      save.disabled = true;
      try {
        const body = {
          name: name.value.trim(),
          scope: scope.value,
          active: active.checked,
          pages: [...checks.querySelectorAll("input:checked")].map(
            (n) => n.value,
          ),
        };
        if (profile) body.id = profile.id;
        await request(url, "POST", body);
        dialog.close();
        toast("角色已保存");
        await showPage();
      } catch (err) {
        showError(err);
      } finally {
        save.disabled = false;
      }
    };
    modal(profile ? "编辑自定义角色" : "创建自定义角色", form);
  }
  const cards = el("div", "stack");
  for (const p of profiles) {
    const line = append(
      el("div", "toolbar"),
      btn("编辑", () => edit(p)),
    );
    if (p.active) line.append(btn("分配给用户", () => assignRoleProfiles(profiles, p.id)));
    cards.append(
      append(
        el("article", "role-card"),
        el("h3", "", p.name),
        note(
          (p.active ? "已启用" : "已停用") +
            " · " +
            roleScopeLabel(p.scope) +
            " · " +
            p.pages.length +
            " 个菜单",
        ),
        line,
      ),
    );
  }
  if (!cards.childElementCount) cards.append(note("暂无自定义角色"));
  area.append(
    panel(
      "自定义角色",
      btn("创建自定义角色", () => edit(null), "primary"),
      profiles.some((profile) => profile.active)
        ? btn("分配自定义角色", () => assignRoleProfiles(profiles))
        : null,
      cards,
    ),
  );
}

function receiptLabel(item) {
  const labels={provider_accepted:"平台已受理 · 收件待核对",smtp_accepted:"邮件服务器已受理 · 收件待核对",
    awaiting_carrier:"等待运营商回执",carrier_failed:"运营商报告失败",carrier_delivered:"运营商报告送达 · 手机收件待核对"};
  const kind=item.kind || item.channel;
  if (item.receipt) return labels[item.receipt.stage] || "状态待核对";
  const status=item.status || item.delivery_status;
  if(status==="delivered") return kind==="inbox" ? "已写入站内信箱" :
    kind==="webhook" ? "Webhook 已应答" : "历史接口已应答 · 缺少终端回执";
  return {pending:"等待发送",failed:"传输失败",unknown:"投递结果未知",accepted:"接口已受理"}[status] || "暂无回执";
}
async function notificationPage(area,p) {
  if (p.id==="channels") {
    const data=await request("/rd/channels?readiness=1");
    const t=el("table"), h=el("tr"), body=el("tbody");
    for(const title of ["渠道","部署配置","所缺配置"]) h.append(el("th","",title));
    for(const row of data.items){
      const tr=el("tr");for(const value of [row.name,row.ready?"可用参数已提供":"待配置",row.missing.join("、") || "—"])
        tr.append(el("td","",value));body.append(tr);
    }
    area.append(panel("外部渠道配置",note("仅检查本机参数和密钥文件。实际送达以测试接收方的收件记录为准。"),
      append(el("div","tablebox"),append(t,append(el("thead"),h),body))));
    return generic(area,p);
  }
  const items=(await request(p.url)).items;
  const out=items.map(row=>({...row,投递状态:receiptLabel(row)}));
  area.append(panel(p.title,table(out,["id","incident_id","kind","投递状态","ts"],row=>rowDetails(p,row))));
}
async function renderFeature(area, p) {
  if (p.id==="channels" || p.id==="deliveries") return notificationPage(area,p);
  if (p.id === "collectors") return collectorHubWorkspace(area,p);
  if (p.id === "stores") return storeWorkspace(area,p);
  if (p.id === "tasks") return taskWorkspace(area,p);
  if (p.id === "agents") return agentsWorkspace(area,p);
  if (["rules", "incidents"].includes(p.id)) return alertWorkbench(area, p);
  if (p.id === "roles") return rolePage(area, p);
  if (p.id === "es-restores") return esRestoresPage(area, p);
  if (p.id === "evidence") return evidencePacksPage(area, p);
  switch (p.kind) {
    case "search":
      return logSearchWorkbench(area, p);
    case "trace":
      return tracePage(area, p);
    case "query":
      return queryPage(area, p);
    case "agent":
      return agentWorkspace(area, p);
    case "chat":
      return chatPage(area, p);
    default:
      return generic(area, p);
  }
}
window.addEventListener("popstate", () =>
  user && view ? showPage() : openApp(),
);
openApp().catch(showError);
