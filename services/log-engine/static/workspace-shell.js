"use strict";

const workspaceSections = [
  ["权限管理", "key", ["users", "roles", "menus", "depts", "posts", "role-profiles"]],
  ["系统监控", "monitor", ["logins", "audit", "online", "services", "ingest"]],
  ["日志管理", "file", ["stores", "search", "saved", "fields", "timeline", "packs", "exports", "deadletters", "es-search"]],
  ["备份管理", "folder", ["snapshots", "policies", "backups", "restores", "slo", "drills", "recall", "replicas", "es-policies", "object-repos", "object-copies", "es-snapshots", "es-restores", "evidence"]],
  ["日志采集", "chain", ["collectors", "tasks", "parsers", "templates", "runs", "syslog", "flow"]],
  ["AI智能体", "spark", ["chat", "agents", "metrics", "agent-alerts", "skills", "skillruns", "schedules", "mcp", "agent-files", "skill-review", "nginx-changes", "reports", "report-inbox"]],
  ["数据分析", "chart", ["es-query", "boards", "query"]],
  ["告警管理", "bell", ["rules", "incidents", "channels", "deliveries"]],
  ["账户", "user", ["profile", "license"]],
];
const workspaceTitles = {roles:"角色管理",menus:"菜单管理",logins:"登录日志",snapshots:"备份列表",tasks:"采集任务",
  "es-query":"DSL 查询",boards:"多维分析",channels:"通知渠道管理"};
const navIcons = {
  home:"M3 10 12 3l9 7 M5 9v11h5v-6h4v6h5V9",
  key:"M13 12l-8 8H2v-3l3-3h3l3-3 M20.5 3.5a5 5 0 1 1-7 7 5 5 0 0 1 7-7 M17 7h.2",
  monitor:"M3 4h18v13H3z M8 21h8 M12 17v4",
  file:"M6 2h8l5 5v15H6z M14 2v6h5 M9 12h7 M9 16h6",
  folder:"M2 6V4h7l3 3h9v13H2V6z",
  chain:"M8 15H6a4 4 0 0 1 0-8h4a4 4 0 0 1 4 4 M16 9h2a4 4 0 0 1 0 8h-4a4 4 0 0 1-4-4 M8 12h8",
  spark:"M12 2l2 7 7 3-7 2-2 8-3-8-7-2 7-3z",
  chart:"M3 3v18h19 M6 16l5-6 4 2 5-8",
  bell:"M5 17c2-2 2-3 2-7a5 5 0 0 1 10 0c0 4 0 5 2 7l1 1H4z M10 21h4",
  alert:"M12 2a10 10 0 1 1-.01 0 M12 6v7 M12 17h.01",
  user:"M12 2a4 4 0 1 1-.01 0 M4 21v-2a8 8 0 0 1 16 0v2",
  menu:"M3 5h18 M3 12h18 M3 19h18",
  search:"M10 3a7 7 0 1 1-.01 0 M15 15l6 6",
};
function shellIcon(name) {
  const node = el("canvas", "shell-icon");
  node.width = node.height = 48;
  node.setAttribute("aria-hidden", "true");
  const ctx = node.getContext("2d");
  ctx.scale(2, 2);
  ctx.strokeStyle = "#ffffff";
  ctx.lineWidth = 1.65;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.stroke(new Path2D(navIcons[name] || navIcons.file));
  return node;
}

function navigationSection(page) {
  return workspaceSections.find(([, , ids]) => ids.includes(page.id))?.[0] || page.group || "工作台";
}
function menuTitle(page) {
  return page.kind === "dashboard" ? "首页" : workspaceTitles[page.id] || page.title;
}
function menuLink(page) {
  const a = linkPage(page);
  a.textContent = menuTitle(page);
  a.title = page.title === a.textContent ? page.title : a.textContent + " · " + page.title;
  if (page.id === current?.id) a.setAttribute("aria-current","page");
  return a;
}
function buildNav() {
  if (!nav) return;
  const term = nav.parentElement.querySelector(".nav-search").value.trim().toLowerCase();
  const previousScroll = nav.scrollTop;
  const expanded = new Set(Array.from(nav.querySelectorAll("details[open]"), n => n.dataset.section));
  const matches = (page, group) => !term || [menuTitle(page),page.title,group].join(" ").toLowerCase().includes(term);
  const available = new Map(pages.map(p => [p.id,p]));
  const next = document.createDocumentFragment();
  const home = pages.find(p => p.kind === "dashboard");
  if (home && matches(home,"工作台")) {
    const a = menuLink(home);
    a.classList.add("nav-home");
    a.prepend(shellIcon("home"));
    next.append(a);
  }
  const groups = workspaceSections.map(([name, icon, ids]) =>
    [name,icon,ids.map(id=>available.get(id)).filter(Boolean)]);
  for (const p of pages) {
    if (p.kind === "dashboard" || workspaceSections.some(([, , ids]) => ids.includes(p.id))) continue;
    let group = groups.find(([name])=>name===navigationSection(p));
    if (!group) {group=[navigationSection(p),"folder",[]];groups.push(group);}
    group[2].push(p);
  }
  for (const [group, icon, entries] of groups) {
    const list = entries.filter(p => matches(p,group));
    if (!list.length) continue;
    const d = el("details");
    d.dataset.section = group;
    d.open = Boolean(term) || expanded.has(group) || list.some(p=>p.id===current?.id);
    const heading = el("summary");
    append(heading,shellIcon(icon),el("span","",group));
    append(d,heading,...list.map(menuLink));
    next.append(d);
  }
  if (!next.childElementCount) next.append(note("未找到匹配的菜单"));
  nav.replaceChildren(next);
  nav.scrollTop = previousScroll;
}

function renderWorkspaceShell() {
  const shell=el("div","shell"), side=el("aside","side");
  side.id="workspace-sidebar";
  const menuToggle=btn("",toggleSide,"shell-toggle");
  menuToggle.append(shellIcon("menu"));
  menuToggle.setAttribute("aria-controls",side.id);
  const mobile=matchMedia("(max-width:720px)");
  function syncToggle() {
    const open=mobile.matches?side.classList.contains("open"):!shell.classList.contains("folded");
    menuToggle.setAttribute("aria-expanded",String(open));
    menuToggle.setAttribute("aria-label",open?"收起侧栏":"展开侧栏");
    menuToggle.title=menuToggle.getAttribute("aria-label");
  }
  function toggleSide() {
    if(mobile.matches) side.classList.toggle("open");
    else shell.classList.toggle("folded");
    syncToggle();
  }
  function closeDrawer() {
    side.classList.remove("open");
    syncToggle();
    menuToggle.focus();
  }
  shell.addEventListener("keydown",event=>{
    if(event.key==="Escape" && side.classList.contains("open")) closeDrawer();
  });
  const shade=btn("",closeDrawer,"nav-shade");
  shade.setAttribute("aria-label","关闭菜单");
  side.addEventListener("click",event=>{if(event.target.closest("a")) syncToggle();});
  mobile.onchange=()=>{side.classList.remove("open");syncToggle();};
  syncToggle();

  const search=el("input","nav-search");
  search.placeholder="搜索菜单";
  search.type="search";
  search.hidden=true;
  search.setAttribute("aria-label","搜索菜单");
  search.oninput=()=>buildNav();
  const searchButton=btn("",()=>{
    search.hidden=!search.hidden;
    searchButton.setAttribute("aria-expanded",String(!search.hidden));
    if(search.hidden){search.value=""; buildNav();}
    else search.focus();
  },"nav-search-toggle");
  searchButton.append(shellIcon("search"));
  searchButton.setAttribute("aria-label","搜索菜单");
  searchButton.setAttribute("aria-expanded","false");
  searchButton.title="搜索菜单";
  nav=el("nav","nav");
  nav.setAttribute("aria-label","主菜单");
  append(side,append(el("div","side-head"),brand(),searchButton),search,nav);

  const header=el("header","top"), crumb=el("span","crumb");
  crumb.id="crumb";
  const account=el("details","account-menu");
  const name=user.nickname||user.username, label=el("summary");
  append(label,el("span","avatar",Array.from(name)[0]), el("span","",name));
  const profile=pages.find(p=>p.id==="profile");
  const accountActions=el("div","account-actions");
  if(profile) accountActions.append(linkPage(profile));
  accountActions.append(btn("退出登录",logout));
  append(account,label,accountActions);
  account.addEventListener("focusout",e=>{if(!account.contains(e.relatedTarget))account.open=false;});
  account.addEventListener("click",e=>{if(e.target.closest("a,button"))account.open=false;});
  const accountTools=append(el("div","top-tools"),btn("刷新",()=>showPage({force:true})),account);
  append(header,append(el("div","crumb-row"),menuToggle,crumb),accountTools);
  view=el("section","content");
  root.replaceChildren(append(shell,side,shade,append(el("section","workspace"),header,view)));
}

function storeColumns(items) {
  if(!items.length) return note("当前账号暂无可见日志库");
  const sorted=[...items].sort((a,b)=>b.events-a.events||a.name.localeCompare(b.name));
  const max=Math.max(1,...sorted.map(item=>item.events));
  const height=Math.ceil(max/4)*4;
  const body=el("div","library-bars"),axis=el("div","library-axis");
  for(let i=4;i>=0;i--)axis.append(el("span","",digits.format(Math.round(height*i/4))));
  const scroll=el("div","library-scroll");scroll.tabIndex=0;scroll.setAttribute("aria-label","各日志库文档数量，左右滚动查看所有日志库");
  const columns=el("div","library-columns");
  columns.style.minWidth=(sorted.length*72)+"px";
  const seek=pages.find(p=>p.id==="search");
  for(const item of sorted){
    const name=item.name+" · "+digits.format(item.events)+" 条";
    const col=el(seek?"a":"div","library-col");
    if(seek) col.href=uri(seek)+"?store_id="+encodeURIComponent(item.store_id);
    col.title=name;col.setAttribute("aria-label",name);
    const bar=el("i");
    bar.style.height=(item.events/height*100)+"%";
    bar.dataset.empty=String(!item.events);
    const label=el("span","library-label",item.name);
    append(col,append(el("span","library-stick"),bar),label);
    columns.append(col);
  }
  return append(body,axis,append(scroll,columns));
}

function renderDashboardContent(area, d, syncing = false) {
  const s=d.stats||{}, libs=s.items||[];
  const metrics=el("div","metrics home-metrics");
  for(const [title,value,icon,tone] of [
    ["日志库数量",libs.length,"folder","cyan"],["日志总数",s.total_events,"file","green"],
    ["告警数量",s.alert_count,"alert","orange"],["在线 Agent",s.online_agents,"monitor","green"],
    ["今日日志",s.events_today_local??s.events_today_utc,"chain","violet"],
  ]){
    const card=metric(title,value);
    card.dataset.tone=tone;
    if(title==="今日日志")card.title="按日志时间统计，时区 "+(s.day_timezone||"UTC");
    card.prepend(append(el("i","metric-icon"),shellIcon(icon)));
    metrics.append(card);
  }
  const dist=panel("各日志库文档数量",storeColumns(libs));
  const share=panel("日志库占比",storeShare(libs));
  const homeCharts=append(el("div","home-charts"),dist,share);
  const operations=panel("最近动态",table(d.activity||[],["at","actor","action"]));
  // 优化（yxl-0.019-ha-rc.1）：首页速率图与日志趋势图统一按业务/本地时区渲染与标注，不再硬编码 UTC
  const dashTz=s.series_timezone||s.day_timezone||"Asia/Shanghai";
  const localTz=browserTimeZone();
  const ingest=panel("每分钟接收速率 · "+timeZoneBadge(localTz),note("本分钟接收 "+digits.format(s.last_minute_events||0)+" 条"),minuteBars(s.ingress_minutes||[],localTz));
  const nodes=[metrics,homeCharts,
    append(el("div","grid2 home-secondary"),panel("日志趋势 · "+timeZoneBadge(dashTz),bars(s.series||[]," 条",{bucket:"day",timeZone:dashTz})),operations),
    ingest,
    panel("常用页面",append(el("div","footerlinks"),
      ...pages.filter(p=>["stores","search","agents","incidents","backups"].includes(p.id)).map(linkPage)))];
  if (syncing) nodes.unshift(el("div","sk-sync-hint","正在后台同步最新数据…"));
  area.replaceChildren(...nodes);
}

// 优化说明（yxl-0.011-ha-rc.1）：首页支持 SWR 秒开——命中前端缓存时先零延迟渲染旧快照，再后台静默拉最新数据无缝更新。
async function dashboard(area, opts = {}) {
  const cacheKey = swrKey("/rd/dashboard");
  const cached = !opts.force ? swrCache.get(cacheKey) : null;
  const endpoint = opts.force ? "/rd/dashboard?refresh=1" : "/rd/dashboard";
  if (cached && opts.target && opts.isCurrent && opts.isCurrent()) {
    renderDashboardContent(opts.target, cached, true);
    request(endpoint).then((fresh) => {
      swrCache.set(cacheKey, fresh);
      if (opts.isCurrent()) renderDashboardContent(opts.target, fresh, false);
    }).catch(() => {
      opts.target.querySelector(".sk-sync-hint")?.remove();
    });
    return;
  }
  const d = await request(endpoint);
  swrCache.set(cacheKey, d);
  renderDashboardContent(area, d, false);
}
