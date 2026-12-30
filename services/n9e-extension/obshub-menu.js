/* ObsHub Nightingale Sidebar Extension v0.4.14 (auto-synced with VERSION)
 * Version History:
 * - v0.4.14 (2026-12-26): 独立拆出「一键配告警」至左侧「快速接入业务」正下方同级（/view/alert-wizard）：
 *     1) OBSHUB_GROUPS -> obshub-onboarding 同级新增「一键配告警」子项与 Keep-Alive Iframe（obshub-iframe-alert-wizard）；
 *     2) 支持冷加载与热切换参数预填（obshubAlertWizardPrefill），抽屉头新增「完整工作台 ↗」跳转，保持 RD-Engineer 隔离。
 * - v0.4.12 (2026-12-26): 左侧主导航「证书监控」旁挂载 <3 天临期证书红色数字徽标（#obshub-sidebar-ssl-badge），对齐告警红点交互。
 * - v0.4.4 (2026-12-24): 优化全局告警入口与防遮挡体验
 *     1) 移除右上角常驻悬浮告警胶囊，彻底归还所有页面右上角操作区（AI「分享」/仪表盘/快速接入/告警规则工具栏零遮挡）；
 *     2) 常驻告警状态入口迁移至左侧导航栏「告警通知」菜单项右侧紧凑徽标（点击弹出侧边实时告警中心，不触发展开子菜单）；
 *     3) 右上角浮窗改为事件驱动短暂展示：仅在「每次刷新/重新登录」或「停留在页面期间出现全新严重故障」时弹出，
 *        10 秒自动收起（鼠标悬停暂停倒计时），并在告警中心内置「智能提醒 / 静默模式」偏好开关。
 * - v0.4.3 (2026-12-24): 修复 AI 会话归档交互 Bug 与查看体验增强（OpenSpec: ai-session-archive-and-delete）
 *     1) 修复 showGlobalToast 第 3 参数不支持回调函数导致点击右下角「查看归档」跳转到 /obshub-ai/chat/()=>{} 空白新建会话页的 Bug；
 *     2) 修复手动归档后仅隐藏「...」按钮容器而整行会话未即时移除的问题，改用 btn.closest("div.group") 并自动折叠空日期分组 <section>；
 *     3) 查看已归档会话（/obshub-ai/chat/<archivedId>）时，自动在顶部标题栏回填真实会话标题 +「已归档」徽标 + 一键「恢复到列表」按钮。
 * - v0.4.2 (2026-12-24):
 *     1) 修复 /obshub-ai 收纳左侧 AI 侧栏后「展开 AI 侧栏」按钮与会话标题首字重叠 20px 的 Bug（CSS :has() + 旧内核兜底类），
 *        并同步处理右上角全局告警角标对会话标题栏右侧「分享」按钮的遮挡；
 *     2) 新增 AI 会话归档与删除管理：拦截 /api/n9e/assistant/chat/history 默认保留最新 30 条活跃会话、超额自动归档，
 *        活跃列表 ... 菜单新增「归档会话」，侧栏底部挂载「已归档会话 (N)」管理抽屉（搜索/查看/恢复/单删/批量清理），
 *        彻底删除强制弹出二次确认框并调用原生 DELETE /api/n9e/assistant/chat/:chatId + 写入删除审计日志。
 * - v0.4.1 (2026-12-23): 新增右上角全局实时严重告警弹窗与铃铛角标（/rd/cockpit/alerts-live），跨 iframe 环境同步。
 * - v0.4.0 (2026-12-23): 新增快速接入、自愈中心入口、全局零代码告警抽屉、智能告警管家横幅与 AI 告警根因诊断抽屉。
 * - v0.3.23 (2026-12-22): 挂载驾驶舱/日志/采集/SSL/链路 Keep-Alive iframe、事件驱动品牌同步与明暗双主题同步。
 */
(function () {
  "use strict";

  const OBSHUB_GROUPS = [
    {
      id: "obshub-onboarding",
      title: "快速接入",
      icon: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"/><path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"/><path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0"/><path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5"/></svg>',
      items: [
        { title: "快速接入业务", href: "/view/onboarding" },
        { title: "一键配告警", href: "/view/alert-wizard" }
      ]
    },
    {
      id: "obshub-cockpit",
      title: "监控驾驶舱",
      icon: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/></svg>',
      items: [
        { title: "监控总屏", href: "/view/cockpit?tab=overview" },
        { title: "业务监控", href: "/view/cockpit?tab=business" },
        { title: "基础设施", href: "/view/cockpit?tab=infra" },
        { title: "中间件监控", href: "/view/cockpit?tab=middleware" }
      ]
    },
    {
      id: "obshub-log-mgmt",
      title: "日志管理",
      icon: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>',
      items: [
        { title: "日志库", href: "/view/stores" },
        { title: "日志查询", href: "/view/search" },
        { title: "保存的检索", href: "/view/saved" },
        { title: "字段字典", href: "/view/fields" },
        { title: "关联时间线", href: "/view/timeline" },
        { title: "内容包", href: "/view/packs" },
        { title: "导出任务", href: "/view/exports" },
        { title: "配额死信", href: "/view/deadletters" },
        { title: "ES 检索", href: "/view/es-search" }
      ]
    },
    {
      id: "obshub-log-collect",
      title: "日志采集",
      icon: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
      items: [
        { title: "Vector / Categraf 采集", href: "/view/collectors" },
        { title: "采集任务", href: "/view/tasks" },
        { title: "样本解析任务", href: "/view/parsers" },
        { title: "解析模板", href: "/view/templates" },
        { title: "采集运行记录", href: "/view/runs" },
        { title: "Syslog 接入", href: "/view/syslog" },
        { title: "传输与索引", href: "/view/flow" }
      ]
    },
    {
      id: "obshub-ssl",
      title: "证书监控",
      icon: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>',
      items: [
        { title: "证书管理", href: "/ssl-console" }
      ]
    },
    {
      id: "obshub-trace",
      title: "链路追踪",
      icon: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"/><circle cx="18" cy="12" r="3"/><circle cx="6" cy="18" r="3"/><line x1="8.7" y1="7.3" x2="15.3" y2="10.7"/><line x1="8.7" y1="16.7" x2="15.3" y2="13.3"/></svg>',
      items: [
        { title: "调用链瀑布图", href: "/trace-console" }
      ]
    },
    {
      id: "obshub-self-healing",
      title: "自愈中心",
      icon: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><polyline points="9 12 11 14 15 10"/></svg>',
      items: [
        { title: "自愈战报与留证", href: "/view/self-healing" }
      ]
    }
  ];

  const CHEVRON_SVG =
    '<svg width="1em" height="1em" fill="currentColor" viewBox="0 0 24 24"><path d="m14.471 11.529-3.333-3.334a.667.667 0 0 0-.943.943L13.057 12l-2.862 2.862a.668.668 0 0 0 .47 1.146.668.668 0 0 0 .473-.203l3.333-3.334a.666.666 0 0 0 0-.942Z"></path></svg>';

  let activeHref = null;
  let prewarmed = false;
  const OPEN_STORAGE_KEY = "obshub_menu_open_v2";
  const DEFAULT_OPEN_STATE = {
    "obshub-onboarding": false,
    "obshub-cockpit": false,
    "obshub-log-mgmt": false,
    "obshub-log-collect": false,
    "obshub-ssl": false,
    "obshub-trace": false,
    "obshub-self-healing": false,
  };
  function loadOpenState() {
    try {
      const saved = JSON.parse(localStorage.getItem(OPEN_STORAGE_KEY) || "{}");
      return Object.assign({}, DEFAULT_OPEN_STATE, saved && typeof saved === "object" ? saved : {});
    } catch (_) {
      return Object.assign({}, DEFAULT_OPEN_STATE);
    }
  }
  function saveOpenState() {
    try { localStorage.setItem(OPEN_STORAGE_KEY, JSON.stringify(openState)); } catch (_) {}
  }
  const openState = loadOpenState();

  function currentTheme() {
    return document.body && document.body.classList.contains("theme-dark") ? "dark" : "light";
  }

  function syncAuthCookie() {
    try {
      const tok = localStorage.getItem("access_token") || "";
      if (tok) {
        document.cookie = "obshub_n9e_token=" + encodeURIComponent(tok) + "; Path=/; SameSite=Lax";
      } else {
        document.cookie = "obshub_n9e_token=; Path=/; Max-Age=0; SameSite=Lax";
      }
    } catch (_) {}
  }

  function syncIframeTheme() {
    const theme = currentTheme();
    const pane = document.getElementById("obshub-pane");
    if (pane) pane.style.background = theme === "dark" ? "#0c0c0e" : "#f7f7f8";
    ["obshub-iframe-log", "obshub-iframe-ssl", "obshub-iframe-cockpit", "obshub-iframe-trace", "obshub-iframe-onboarding", "obshub-iframe-alert-wizard", "obshub-iframe-self-healing"].forEach((id) => {
      const iframe = document.getElementById(id);
      if (iframe && iframe.contentDocument && iframe.contentDocument.documentElement) {
        iframe.contentDocument.documentElement.dataset.n9eTheme = theme;
      }
    });
  }

  function ensureStyles() {
    if (document.getElementById("obshub-menu-style")) return;
    const style = document.createElement("style");
    style.id = "obshub-menu-style";
    style.textContent = `
      .obshub-group .obshub-chev { transition: transform 150ms ease; display: inline-flex; }
      .obshub-group.is-open .obshub-chev { transform: rotate(90deg); }
      .obshub-subitem.is-active { background: var(--obshub-active-bg, rgba(108, 83, 177, 0.14)) !important; font-weight: 600; }
      .obshub-subitem.is-active span { color: var(--obshub-active-text, #6c53b1) !important; }
      body.theme-dark .obshub-subitem.is-active { background: rgba(148, 112, 255, 0.22) !important; }
      body.theme-dark .obshub-subitem.is-active span { color: #b89eff !important; }
      body.obshub-embed-active [id="#tailwind"] .side-menu-section-list > div:not(.obshub-group),
      body.obshub-embed-active [id="#tailwind"] .side-menu-section-list > div:not(.obshub-group) *,
      body.obshub-embed-active [id="#tailwind"] [data-radix-scroll-area-viewport] a:not(.obshub-subitem) {
        --fc-sidemenu-item-active-bg: transparent !important;
        --fc-sidemenu-item-active-text: var(--fc-sidemenu-item-text) !important;
      }
      body.obshub-embed-active [id="#tailwind"] .side-menu-section-list > div:not(.obshub-group) [class*="bg-[var(--fc-sidemenu-item-active-bg)]"],
      body.obshub-embed-active [id="#tailwind"] .side-menu-section-list > div:not(.obshub-group) a[aria-current="page"],
      body.obshub-embed-active [id="#tailwind"] .side-menu-section-list > div:not(.obshub-group) [class*="text-[var(--fc-sidemenu-item-active-text)]"] {
        background: transparent !important;
        color: var(--fc-sidemenu-item-text) !important;
        font-weight: 400 !important;
      }
      body.obshub-embed-active [id="#tailwind"] .side-menu-section-list > div:not(.obshub-group) [class*="before:bg-"]::before,
      body.obshub-embed-active [id="#tailwind"] .side-menu-section-list > div:not(.obshub-group) [class*="border-l-2"] {
        background: transparent !important;
        border-left-color: transparent !important;
      }
      #obshub-pane { position: absolute; inset: 0; width: 100%; height: 100%; z-index: 40; background: var(--fc-fill-1, #f7f7f8); display: none; }
      #obshub-pane iframe { width: 100%; height: 100%; border: none; display: none; }
      #obshub-pane iframe.is-visible { display: block; }
      #obshub-loading-bar { position: absolute; top: 0; left: 0; right: 0; height: 2px; z-index: 50; background: linear-gradient(90deg, #6c53b1, #9470ff, #6c53b1); background-size: 200% 100%; animation: obshubBar 1s linear infinite; display: none; }
      @keyframes obshubBar { 0% { background-position: 100% 0; } 100% { background-position: -100% 0; } }

      /* Global Zero-Code Alert Drawer (Light & Dark Dual Theme) */
      #obshub-alert-mask { position: fixed; inset: 0; z-index: 1050; background: rgba(15, 18, 28, 0.48); display: none; justify-content: flex-end; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
      #obshub-alert-mask.is-open { display: flex; }
      #obshub-alert-drawer { width: min(520px, 94vw); height: 100%; background: #ffffff; color: #181c25; border-left: 1px solid #e3e5ea; display: flex; flex-direction: column; box-shadow: -12px 0 36px rgba(0, 0, 0, 0.22); }
      body.theme-dark #obshub-alert-drawer { background: #161618; color: #f2f2f2; border-left-color: #2c2c32; }
      .oad-head { padding: 15px 20px; border-bottom: 1px solid #e3e5ea; display: flex; align-items: center; justify-content: space-between; gap: 10px; }
      body.theme-dark .oad-head { border-bottom-color: #2c2c32; }
      .oad-head h3 { margin: 0; font-size: 15.5px; font-weight: 700; display: flex; align-items: center; gap: 6px; }
      .oad-body { flex: 1; overflow-y: auto; padding: 16px 20px; font-size: 13px; }
      .oad-foot { padding: 12px 20px; border-top: 1px solid #e3e5ea; display: flex; align-items: center; justify-content: space-between; gap: 10px; }
      body.theme-dark .oad-foot { border-top-color: #2c2c32; }
      .oad-field { margin-bottom: 13px; }
      .oad-field label { display: block; font-size: 12px; font-weight: 600; margin-bottom: 5px; }
      .oad-field input, .oad-field select { width: 100%; height: 34px; padding: 0 10px; border-radius: 7px; border: 1px solid #d5d8e0; background: #fff; color: #181c25; font-size: 13px; outline: none; box-sizing: border-box; }
      body.theme-dark .oad-field input, body.theme-dark .oad-field select { background: #222228; color: #f2f2f2; border-color: #34343c; }
      .oad-row2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
      .oad-baseline { border: 1px solid #e3e5ea; background: #f6f7fa; border-radius: 9px; padding: 10px 12px; margin-bottom: 13px; font-size: 12px; }
      body.theme-dark .oad-baseline { background: #1e1e24; border-color: #2e2e36; }
      .oad-prom { background: #151822; color: #e5e7eb; padding: 9px 11px; border-radius: 7px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; word-break: break-all; margin-top: 6px; }
      .oad-btn { height: 34px; padding: 0 14px; border-radius: 7px; font-size: 12.5px; font-weight: 600; cursor: pointer; border: 1px solid #d5d8e0; background: #f4f5f8; color: #181c25; white-space: nowrap; }
      body.theme-dark .oad-btn { background: #24242b; color: #f2f2f2; border-color: #363640; }
      .oad-btn.oad-btn-primary, body.theme-dark .oad-btn.oad-btn-primary { background: #6c53b1; color: #ffffff; border-color: #6c53b1; }
      .oad-btn.oad-btn-primary:hover, body.theme-dark .oad-btn.oad-btn-primary:hover { background: #7f64cc; border-color: #7f64cc; }
      .oad-btn.oad-btn-primary:disabled, body.theme-dark .oad-btn.oad-btn-primary:disabled { opacity: 0.55; cursor: not-allowed; }
      .oad-msg { padding: 8px 11px; border-radius: 7px; font-size: 12px; margin-bottom: 12px; display: none; }
      .oad-msg.is-warn { display: block; background: #fef3c7; color: #92400e; }
      .oad-msg.is-err { display: block; background: #fee2e2; color: #b91c1c; }
      .oad-msg.is-ok { display: block; background: #dcfce7; color: #166534; }
      body.theme-dark .oad-msg.is-warn { background: rgba(245, 194, 10, 0.16); color: #fbbf24; }
      body.theme-dark .oad-msg.is-err { background: rgba(239, 67, 67, 0.18); color: #f87171; }
      body.theme-dark .oad-msg.is-ok { background: rgba(34, 197, 94, 0.18); color: #4ade80; }

      /* Smart Alert Steward Banner on Nightingale Alert Pages */
      #obshub-steward-banner { margin: 10px 16px 14px; padding: 12px 16px; border-radius: 10px; border: 1px solid rgba(108, 83, 177, 0.35); background: linear-gradient(90deg, rgba(108, 83, 177, 0.08), rgba(148, 112, 255, 0.04)); color: #181c25; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; font-size: 12.5px; display: none; position: relative; z-index: 2; }
      body.theme-dark #obshub-steward-banner { background: linear-gradient(90deg, rgba(148, 112, 255, 0.16), rgba(108, 83, 177, 0.08)); border-color: rgba(148, 112, 255, 0.42); color: #f2f2f2; }
      .osb-top { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
      .osb-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
      .osb-chip { display: inline-flex; align-items: center; gap: 5px; padding: 3px 9px; border-radius: 999px; border: 1px solid rgba(108, 83, 177, 0.3); background: rgba(255,255,255,0.7); font-size: 12px; cursor: pointer; }
      body.theme-dark .osb-chip { background: rgba(24,24,30,0.7); }
      #obshub-global-toast { position: fixed; right: 22px; bottom: 22px; z-index: 1100; background: #181c25; color: #ffffff; padding: 10px 15px; border-radius: 9px; font-size: 13px; font-weight: 500; box-shadow: 0 10px 28px rgba(0, 0, 0, 0.28); display: none; align-items: center; gap: 10px; max-width: min(460px, 90vw); font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
      body.theme-dark #obshub-global-toast { background: #262630; border: 1px solid #3c3c48; }
      #obshub-global-toast a { color: #b89eff; text-decoration: underline; white-space: nowrap; font-weight: 600; cursor: pointer; }

      /* AI Contextual Alert Diagnosis Bar & Drawer (v0.4.0 Phase 2) */
      #obshub-ai-diag-bar { margin: 10px 16px 12px; padding: 10px 14px; border-radius: 10px; border: 1px solid #e3e5ea; background: #ffffff; color: #181c25; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; font-size: 12.5px; display: none; position: relative; z-index: 2; }
      body.theme-dark #obshub-ai-diag-bar { background: #1a1a20; border-color: #2e2e38; color: #f2f2f2; }
      .oadb-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
      .oadb-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
      .oadb-chip { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 7px; border: 1px solid #d5d8e0; background: #f6f7fa; color: #181c25; font-size: 12px; cursor: pointer; transition: border-color 120ms ease; max-width: 320px; }
      .oadb-chip:hover { border-color: #6c53b1; }
      body.theme-dark .oadb-chip { background: #23232b; border-color: #353542; color: #f2f2f2; }
      body.theme-dark .oadb-chip:hover { border-color: #9470ff; }
      .oadb-chip-txt { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      .oadb-pill { display: inline-flex; align-items: center; gap: 4px; padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: 600; }
      .oadb-pill.is-ai { background: rgba(108, 83, 177, 0.14); color: #6c53b1; }
      .oadb-pill.is-deg { background: rgba(245, 158, 11, 0.15); color: #b45309; }
      .oadb-pill.is-ok { background: rgba(34, 197, 94, 0.15); color: #15803d; }
      .oadb-pill.is-err { background: rgba(239, 68, 68, 0.15); color: #b91c1c; }
      body.theme-dark .oadb-pill.is-ai { background: rgba(148, 112, 255, 0.22); color: #c4b5fd; }
      body.theme-dark .oadb-pill.is-deg { background: rgba(245, 194, 10, 0.2); color: #fbbf24; }
      body.theme-dark .oadb-pill.is-ok { background: rgba(34, 197, 94, 0.2); color: #4ade80; }
      body.theme-dark .oadb-pill.is-err { background: rgba(239, 68, 68, 0.22); color: #f87171; }

      #obshub-ai-diag-mask { position: fixed; inset: 0; z-index: 1060; background: rgba(15, 18, 28, 0.48); display: none; justify-content: flex-end; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
      #obshub-ai-diag-mask.is-open { display: flex; }
      #obshub-ai-diag-drawer { width: min(620px, 95vw); height: 100%; background: #ffffff; color: #181c25; border-left: 1px solid #e3e5ea; display: flex; flex-direction: column; box-shadow: -12px 0 36px rgba(0, 0, 0, 0.24); }
      body.theme-dark #obshub-ai-diag-drawer { background: #161618; color: #f2f2f2; border-left-color: #2c2c32; }
      .aid-sec { border: 1px solid #e3e5ea; border-radius: 9px; padding: 11px 13px; margin-bottom: 12px; background: #fafbfc; }
      body.theme-dark .aid-sec { background: #1c1c22; border-color: #2c2c36; }
      .aid-sec h4 { margin: 0 0 8px; font-size: 12.5px; font-weight: 700; display: flex; align-items: center; gap: 6px; }
      .aid-cause { padding: 8px 10px; border-radius: 7px; border: 1px solid #e6e8ee; background: #ffffff; margin-bottom: 7px; }
      body.theme-dark .aid-cause { background: #22222a; border-color: #32323e; }
      .aid-cause:last-child { margin-bottom: 0; }
      .aid-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px; }
      .aid-kpi { padding: 8px 10px; border-radius: 7px; background: #ffffff; border: 1px solid #e6e8ee; }
      body.theme-dark .aid-kpi { background: #22222a; border-color: #32323e; }
      .aid-log-item { padding: 7px 9px; border-radius: 6px; background: #151822; color: #e5e7eb; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; margin-bottom: 6px; word-break: break-all; }
      .aid-link-btn { display: inline-flex; align-items: center; gap: 5px; height: 28px; padding: 0 10px; border-radius: 6px; border: 1px solid rgba(108, 83, 177, 0.38); background: rgba(108, 83, 177, 0.08); color: #6c53b1; font-size: 12px; font-weight: 600; cursor: pointer; text-decoration: none; }
      body.theme-dark .aid-link-btn { background: rgba(148, 112, 255, 0.16); border-color: rgba(148, 112, 255, 0.42); color: #c4b5fd; }
      .aid-list-item { padding: 9px 11px; border-radius: 8px; border: 1px solid #e3e5ea; background: #ffffff; margin-bottom: 8px; cursor: pointer; }
      .aid-list-item:hover { border-color: #6c53b1; }
      body.theme-dark .aid-list-item { background: #202028; border-color: #30303c; }
      body.theme-dark .aid-list-item:hover { border-color: #9470ff; }

      /* Global Transient Alert Stack (top-right, 10s auto-hide) + Sidebar「告警通知」Badge & Panel (v0.4.4) */
      #obshub-alert-corner { position: fixed; top: 14px; right: 18px; z-index: 1040; display: flex; flex-direction: column; align-items: flex-end; gap: 8px; max-width: min(390px, 92vw); pointer-events: none; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
      #obshub-alert-corner > * { pointer-events: auto; }
      #obshub-sidebar-alert-badge,
      #obshub-sidebar-ssl-badge { display: none; align-items: center; justify-content: center; gap: 4px; min-width: 19px; height: 18px; padding: 0 5px; margin-right: 4px; border-radius: 999px; border: none; background: #ef4444; color: #ffffff; font-size: 11px; font-weight: 700; line-height: 1; cursor: pointer; flex-shrink: 0; box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.55); animation: oacPulse 2s infinite; transition: transform 120ms ease; }
      #obshub-sidebar-alert-badge:hover,
      #obshub-sidebar-ssl-badge:hover { transform: scale(1.08); }
      #obshub-sidebar-alert-badge.is-warn-only { background: #f59e0b; color: #ffffff; animation: none; box-shadow: none; }
      .oac-dot { width: 8px; height: 8px; border-radius: 50%; background: #ef4444; box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.55); animation: oacPulse 1.8s infinite; }
      @keyframes oacPulse { 0% { box-shadow: 0 0 0 0 rgba(239,68,68,0.6); } 70% { box-shadow: 0 0 0 7px rgba(239,68,68,0); } 100% { box-shadow: 0 0 0 0 rgba(239,68,68,0); } }
      #obshub-alert-stack { display: flex; flex-direction: column; gap: 8px; width: 100%; }
      .oac-card { width: 372px; max-width: 92vw; background: #ffffff; color: #181c25; border: 1px solid rgba(239, 68, 68, 0.45); border-left: 4px solid #ef4444; border-radius: 10px; padding: 11px 13px; box-shadow: 0 10px 28px rgba(15, 23, 42, 0.18); position: relative; overflow: hidden; }
      .oac-card.is-summary { border-color: rgba(245, 158, 11, 0.45); border-left-color: #f59e0b; }
      body.theme-dark .oac-card { background: #1a1a22; color: #f2f2f2; border-color: rgba(239, 68, 68, 0.55); box-shadow: 0 12px 32px rgba(0, 0, 0, 0.5); }
      body.theme-dark .oac-card.is-summary { border-color: rgba(245, 194, 10, 0.5); border-left-color: #f59e0b; }
      .oac-card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; margin-bottom: 5px; }
      .oac-card-title { font-size: 13px; font-weight: 700; line-height: 1.35; display: flex; align-items: center; gap: 6px; }
      .oac-badge { display: inline-flex; align-items: center; padding: 1px 6px; border-radius: 999px; font-size: 10.5px; font-weight: 700; background: #fee2e2; color: #dc2626; flex-shrink: 0; }
      .oac-badge.warn { background: #fef3c7; color: #b45309; }
      body.theme-dark .oac-badge { background: rgba(239, 68, 68, 0.22); color: #f87171; }
      body.theme-dark .oac-badge.warn { background: rgba(245, 194, 10, 0.2); color: #fbbf24; }
      .oac-detail { font-size: 12px; color: #64748b; line-height: 1.45; margin-bottom: 9px; word-break: break-word; }
      body.theme-dark .oac-detail { color: #9ca3af; }
      .oac-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
      .oac-btn { height: 26px; padding: 0 9px; border-radius: 6px; border: 1px solid #d5d8e0; background: #f6f7fa; color: #181c25; font-size: 11.5px; font-weight: 600; cursor: pointer; }
      .oac-btn:hover { border-color: #6c53b1; color: #6c53b1; }
      .oac-btn.primary { background: #dc2626; border-color: #dc2626; color: #ffffff; }
      .oac-btn.primary:hover { background: #b91c1c; border-color: #b91c1c; color: #ffffff; }
      body.theme-dark .oac-btn { background: #262630; border-color: #3a3a48; color: #f2f2f2; }
      body.theme-dark .oac-btn.primary { background: #dc2626; border-color: #dc2626; color: #ffffff; }
      .oac-x { border: none; background: transparent; color: #94a3b8; cursor: pointer; font-size: 14px; line-height: 1; padding: 2px 4px; }
      .oac-x:hover { color: #ef4444; }
      #obshub-alert-popover { display: none; position: fixed; left: 180px; bottom: 24px; z-index: 1055; width: 400px; max-width: calc(100vw - 200px); max-height: min(74vh, 580px); overflow-y: auto; background: #ffffff; color: #181c25; border: 1px solid #e3e5ea; border-radius: 11px; padding: 13px 14px; box-shadow: 0 16px 42px rgba(15, 23, 42, 0.24); font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
      #obshub-alert-popover.is-open { display: block; }
      body.theme-dark #obshub-alert-popover { background: #18181f; color: #f2f2f2; border-color: #2f2f3b; box-shadow: 0 18px 46px rgba(0, 0, 0, 0.58); }
      .oac-pop-item { padding: 8px 10px; border: 1px solid #e3e5ea; border-radius: 8px; margin-bottom: 7px; background: #fafbfc; }
      body.theme-dark .oac-pop-item { background: #21212a; border-color: #30303c; }

      /* v0.4.2: AI Sidebar Collapse Overlap Fix (v0.4.4 removed right-padding hack as top-right bell is moved to sidebar) */
      body.obshub-ai-route main:has(> button.absolute.left-3.top-3) > div.flex.h-full > div.h-12.border-b,
      body.obshub-ai-route main.obshub-ai-sidebar-collapsed > div.flex.h-full > div.h-12.border-b {
        padding-left: 48px !important;
        transition: padding-left 120ms ease;
      }
      body.obshub-ai-route main > button.absolute.left-3.top-3 {
        top: 12px !important;
        left: 12px !important;
        border-radius: 6px;
      }

      /* v0.4.2: AI Session Archive Sidebar Entry, Drawer & Two-Step Delete Modal */
      #obshub-ai-archive-wrap { padding: 8px 10px; border-top: 1px solid rgba(128, 128, 148, 0.22); flex-shrink: 0; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
      #obshub-ai-archive-btn { width: 100%; height: 32px; padding: 0 10px; border-radius: 7px; border: 1px solid #e3e5ea; background: #f7f8fb; color: #181c25; font-size: 12.5px; font-weight: 600; cursor: pointer; display: flex; align-items: center; justify-content: space-between; gap: 6px; transition: border-color 120ms, background 120ms; }
      #obshub-ai-archive-btn:hover { border-color: #6c53b1; color: #6c53b1; background: #f3eefc; }
      body.theme-dark #obshub-ai-archive-btn { background: #202028; border-color: #32323e; color: #e5e7eb; }
      body.theme-dark #obshub-ai-archive-btn:hover { border-color: #9470ff; color: #c4b5fd; background: rgba(148, 112, 255, 0.14); }
      .oaa-count { display: inline-flex; align-items: center; justify-content: center; min-width: 20px; height: 18px; padding: 0 6px; border-radius: 999px; font-size: 11px; font-weight: 700; background: rgba(108, 83, 177, 0.14); color: #6c53b1; }
      body.theme-dark .oaa-count { background: rgba(148, 112, 255, 0.22); color: #c4b5fd; }
      #obshub-ai-archive-mask { position: fixed; inset: 0; z-index: 1065; background: rgba(15, 18, 28, 0.45); display: none; justify-content: flex-end; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
      #obshub-ai-archive-mask.is-open { display: flex; }
      #obshub-ai-archive-drawer { width: min(460px, 94vw); height: 100%; background: #ffffff; color: #181c25; border-left: 1px solid #e3e5ea; display: flex; flex-direction: column; box-shadow: -12px 0 36px rgba(0, 0, 0, 0.22); }
      body.theme-dark #obshub-ai-archive-drawer { background: #161618; color: #f2f2f2; border-left-color: #2c2c32; }
      .oaa-toolbar { padding: 10px 16px; border-bottom: 1px solid #e3e5ea; display: flex; flex-direction: column; gap: 8px; }
      body.theme-dark .oaa-toolbar { border-bottom-color: #2c2c32; }
      .oaa-search { width: 100%; height: 32px; padding: 0 10px; border-radius: 7px; border: 1px solid #d5d8e0; background: #ffffff; color: #181c25; font-size: 12.5px; outline: none; box-sizing: border-box; }
      .oaa-search:focus { border-color: #6c53b1; }
      body.theme-dark .oaa-search { background: #222228; color: #f2f2f2; border-color: #363640; }
      .oaa-rule-hint { font-size: 11.5px; color: #64748b; display: flex; align-items: center; justify-content: space-between; gap: 8px; }
      body.theme-dark .oaa-rule-hint { color: #9ca3af; }
      .oaa-list { flex: 1; overflow-y: auto; padding: 12px 16px; }
      .oaa-item { border: 1px solid #e3e5ea; border-radius: 9px; padding: 10px 12px; margin-bottom: 9px; background: #fafbfc; transition: border-color 120ms; }
      .oaa-item:hover { border-color: #6c53b1; }
      body.theme-dark .oaa-item { background: #1e1e26; border-color: #2f2f3b; }
      .oaa-item-title { font-size: 13px; font-weight: 600; line-height: 1.4; margin-bottom: 4px; word-break: break-word; cursor: pointer; }
      .oaa-item-title:hover { color: #6c53b1; }
      body.theme-dark .oaa-item-title:hover { color: #c4b5fd; }
      .oaa-item-meta { font-size: 11.5px; color: #64748b; display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
      body.theme-dark .oaa-item-meta { color: #9ca3af; }
      .oaa-tag { display: inline-flex; align-items: center; padding: 1px 6px; border-radius: 999px; font-size: 10.5px; font-weight: 600; background: #e8ebf2; color: #475569; }
      .oaa-tag.is-auto { background: #fef3c7; color: #b45309; }
      body.theme-dark .oaa-tag { background: #2c2c38; color: #cbd5e1; }
      body.theme-dark .oaa-tag.is-auto { background: rgba(245, 194, 10, 0.18); color: #fbbf24; }
      .oaa-item-ops { display: flex; align-items: center; gap: 6px; margin-top: 8px; }
      .oaa-btn-danger { height: 26px; padding: 0 9px; border-radius: 6px; border: 1px solid rgba(220, 38, 38, 0.38); background: rgba(239, 68, 68, 0.08); color: #dc2626; font-size: 11.5px; font-weight: 600; cursor: pointer; }
      .oaa-btn-danger:hover { background: #dc2626; color: #ffffff; border-color: #dc2626; }
      body.theme-dark .oaa-btn-danger { color: #f87171; background: rgba(239, 68, 68, 0.14); border-color: rgba(248, 113, 113, 0.42); }
      body.theme-dark .oaa-btn-danger:hover { background: #dc2626; color: #ffffff; }
      #obshub-ai-del-mask { position: fixed; inset: 0; z-index: 1090; background: rgba(15, 18, 28, 0.56); display: none; align-items: center; justify-content: center; padding: 16px; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; }
      #obshub-ai-del-mask.is-open { display: flex; }
      #obshub-ai-del-modal { width: min(420px, 94vw); background: #ffffff; color: #181c25; border: 1px solid #e3e5ea; border-radius: 12px; padding: 18px 20px; box-shadow: 0 18px 48px rgba(0, 0, 0, 0.28); }
      body.theme-dark #obshub-ai-del-modal { background: #1c1c22; color: #f2f2f2; border-color: #32323e; }
      .oaa-del-warn { background: #fee2e2; color: #b91c1c; border-radius: 8px; padding: 9px 11px; font-size: 12px; margin: 10px 0 12px; line-height: 1.5; }
      body.theme-dark .oaa-del-warn { background: rgba(239, 68, 68, 0.18); color: #fca5a5; }
      .oaa-del-target { font-size: 12.5px; font-weight: 600; padding: 8px 10px; border-radius: 7px; background: #f6f7fa; border: 1px solid #e3e5ea; word-break: break-word; max-height: 92px; overflow-y: auto; }
      body.theme-dark .oaa-del-target { background: #262630; border-color: #353542; }
    `;
    document.head.appendChild(style);
  }

  function ensurePane() {
    const content = document.querySelector("#root > div > div.content");
    if (!content) return null;
    if (getComputedStyle(content).position === "static") content.style.position = "relative";
    let pane = document.getElementById("obshub-pane");
    if (!pane) {
      pane = document.createElement("div");
      pane.id = "obshub-pane";
      pane.innerHTML =
        '<div id="obshub-loading-bar"></div>' +
        '<iframe id="obshub-iframe-log" title="ObsHub Logs"></iframe>' +
        '<iframe id="obshub-iframe-ssl" title="ObsHub SSL"></iframe>' +
        '<iframe id="obshub-iframe-cockpit" title="ObsHub Cockpit"></iframe>' +
        '<iframe id="obshub-iframe-trace" title="ObsHub Trace"></iframe>' +
        '<iframe id="obshub-iframe-onboarding" title="ObsHub Onboarding"></iframe>' +
        '<iframe id="obshub-iframe-alert-wizard" title="ObsHub Alert Wizard"></iframe>' +
        '<iframe id="obshub-iframe-self-healing" title="ObsHub Self Healing"></iframe>';
      content.appendChild(pane);
      ["obshub-iframe-log", "obshub-iframe-ssl", "obshub-iframe-cockpit", "obshub-iframe-trace", "obshub-iframe-onboarding", "obshub-iframe-alert-wizard", "obshub-iframe-self-healing"].forEach((id) => {
        const f = document.getElementById(id);
        f.addEventListener("load", () => {
          f.dataset.loaded = "1";
          const bar = document.getElementById("obshub-loading-bar");
          if (bar) bar.style.display = "none";
          syncIframeTheme();
          if (id === "obshub-iframe-log" && f.dataset.pendingHref) {
            const pending = f.dataset.pendingHref;
            delete f.dataset.pendingHref;
            try {
              if (f.contentWindow && typeof f.contentWindow.obshubNavigate === "function") {
                f.contentWindow.obshubNavigate(pending);
              }
            } catch (_) {}
          }
        });
      });
    }
    return pane;
  }

  function prewarmLogIframe() {
    if (prewarmed) return;
    if (!localStorage.getItem("access_token")) return;
    const pane = ensurePane();
    if (!pane) return;
    const logFrame = document.getElementById("obshub-iframe-log");
    if (!logFrame || logFrame.getAttribute("src")) return;
    prewarmed = true;
    let initHref = "/view/search";
    const h = window.location.hash ? window.location.hash.slice(1) : "";
    if (
      h.startsWith("/view/") &&
      !h.startsWith("/view/cockpit") &&
      !h.startsWith("/view/onboarding") &&
      !h.startsWith("/view/alert-wizard") &&
      !h.startsWith("/view/self-healing")
    ) {
      initHref = h;
    }
    const deferParam = initHref.split("?")[0] === "/view/search" ? "&defer=1" : "";
    logFrame.setAttribute(
      "src",
      initHref + (initHref.includes("?") ? "&" : "?") + "embed=1" + deferParam + "&theme=" + currentTheme()
    );
  }

  // v0.4.6.4: 按 Nightingale 用户角色动态裁剪侧栏菜单（RD-Engineer 仅展示日志查询、导出任务、链路追踪）
  const RD_SCOPED_ROLES = new Set(["RD-Engineer", "研发工程师"]);
  const RD_ALLOWED_HREFS = new Set(["/view/search", "/view/exports", "/trace-console"]);
  const userProfileState = { token: "", loaded: false, loading: false, isAdmin: false, isRdScoped: false, roles: [] };

  function isRdAllowedHref(href) {
    const clean = String(href || "").split("?")[0];
    return RD_ALLOWED_HREFS.has(clean) || clean.startsWith("/jaeger/");
  }

  function getVisibleGroups() {
    if (!userProfileState.isRdScoped) return OBSHUB_GROUPS;
    return [
      {
        id: "obshub-log-mgmt",
        title: "日志管理",
        icon: OBSHUB_GROUPS.find((g) => g.id === "obshub-log-mgmt").icon,
        items: [
          { title: "日志查询", href: "/view/search" },
          { title: "导出任务", href: "/view/exports" }
        ]
      },
      {
        id: "obshub-trace",
        title: "链路追踪",
        icon: OBSHUB_GROUPS.find((g) => g.id === "obshub-trace").icon,
        items: [
          { title: "调用链瀑布图", href: "/trace-console" }
        ]
      }
    ];
  }

  function ensureUserProfile(onReady) {
    const tok = localStorage.getItem("access_token") || "";
    if (!tok) return;
    if (userProfileState.loaded && userProfileState.token === tok) {
      if (onReady) onReady();
      return;
    }
    if (userProfileState.loading && userProfileState.token === tok) return;
    userProfileState.token = tok;
    userProfileState.loading = true;
    fetch("/api/n9e/self/profile", {
      credentials: "same-origin",
      headers: { Authorization: "Bearer " + tok, Accept: "application/json" }
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((doc) => {
        userProfileState.loading = false;
        const dat = doc && doc.dat ? doc.dat : null;
        if (!dat) return;
        const roles = Array.isArray(dat.roles) ? dat.roles.map((x) => String(x || "").trim()) : [];
        const isAdmin = roles.includes("Admin") || dat.username === "root";
        const isRdScoped = !isAdmin && roles.some((r) => RD_SCOPED_ROLES.has(r));
        const changed = userProfileState.isRdScoped !== isRdScoped || !userProfileState.loaded;
        userProfileState.roles = roles;
        userProfileState.isAdmin = isAdmin;
        userProfileState.isRdScoped = isRdScoped;
        userProfileState.loaded = true;
        if (changed) {
          const side = document.getElementById("#tailwind");
          if (side) side.querySelectorAll(".obshub-group").forEach((el) => el.remove());
          inject();
          if (isRdScoped) {
            if (activeHref && !isRdAllowedHref(activeHref)) {
              showEmbedded("/view/search");
            } else if (!activeHref && (window.location.pathname === "/" || window.location.pathname === "/landing")) {
              showEmbedded("/view/search");
            }
          }
        }
        if (onReady) onReady();
      })
      .catch(() => {
        userProfileState.loading = false;
      });
  }

  function showEmbedded(href) {
    if (userProfileState.isRdScoped && !isRdAllowedHref(href)) {
      showGlobalToast("当前研发账号仅授权日志查询、导出任务与链路追踪", "warn");
      href = "/view/search";
    }
    syncAuthCookie();
    const pane = ensurePane();
    if (!pane) return;
    const logFrame = document.getElementById("obshub-iframe-log");
    const sslFrame = document.getElementById("obshub-iframe-ssl");
    const cockpitFrame = document.getElementById("obshub-iframe-cockpit");
    const traceFrame = document.getElementById("obshub-iframe-trace");
    const onbFrame = document.getElementById("obshub-iframe-onboarding");
    const awFrame = document.getElementById("obshub-iframe-alert-wizard");
    const healFrame = document.getElementById("obshub-iframe-self-healing");
    const bar = document.getElementById("obshub-loading-bar");
    const theme = currentTheme();
    const isOnboarding = href === "/view/onboarding" || href.startsWith("/view/onboarding?");
    const isAlertWizard = href === "/view/alert-wizard" || href.startsWith("/view/alert-wizard?");
    const isSelfHealing = href === "/view/self-healing" || href.startsWith("/view/self-healing?");
    const isCockpit = href === "/view/cockpit" || href.startsWith("/view/cockpit?");
    const isTrace = href === "/trace-console" || href.startsWith("/trace-console?") || href.startsWith("/jaeger/");
    const isLog = !isOnboarding && !isAlertWizard && !isSelfHealing && !isCockpit && !isTrace && href.startsWith("/view/");

    pane.style.display = "block";
    const allFrames = [logFrame, sslFrame, cockpitFrame, traceFrame, onbFrame, awFrame, healFrame];
    if (isOnboarding) {
      allFrames.forEach((f) => f && f.classList.remove("is-visible"));
      onbFrame.classList.add("is-visible");
      const target = href + (href.includes("?") ? "&" : "?") + "embed=1&theme=" + theme;
      if (!onbFrame.getAttribute("src")) {
        if (bar) bar.style.display = "block";
        onbFrame.setAttribute("src", target);
      }
    } else if (isAlertWizard) {
      allFrames.forEach((f) => f && f.classList.remove("is-visible"));
      awFrame.classList.add("is-visible");
      const target = href + (href.includes("?") ? "&" : "?") + "embed=1&theme=" + theme;
      let handled = false;
      if (awFrame.dataset.loaded === "1") {
        try {
          if (awFrame.contentWindow && typeof awFrame.contentWindow.obshubAlertWizardPrefill === "function") {
            const qIdx = href.indexOf("?");
            const qp = qIdx >= 0 ? Object.fromEntries(new URLSearchParams(href.slice(qIdx + 1))) : {};
            awFrame.contentWindow.obshubAlertWizardPrefill(qp);
            handled = true;
          }
        } catch (_) {}
      }
      if (!handled && (!awFrame.getAttribute("src") || href.includes("?"))) {
        if (bar) bar.style.display = "block";
        awFrame.setAttribute("src", target);
      }
    } else if (isSelfHealing) {
      allFrames.forEach((f) => f && f.classList.remove("is-visible"));
      healFrame.classList.add("is-visible");
      const target = href + (href.includes("?") ? "&" : "?") + "embed=1&theme=" + theme;
      if (!healFrame.getAttribute("src")) {
        if (bar) bar.style.display = "block";
        healFrame.setAttribute("src", target);
      }
    } else if (isTrace) {
      allFrames.forEach((f) => f && f.classList.remove("is-visible"));
      traceFrame.classList.add("is-visible");
      let traceHref = href;
      if (traceHref === "/trace-console" && window.location.hash) {
        const qIdx = window.location.hash.indexOf("?");
        if (qIdx >= 0) {
          const hp = new URLSearchParams(window.location.hash.slice(qIdx + 1));
          const cand = (hp.get("traceId") || hp.get("query_string") || "").trim();
          if (/^[a-f0-9]{32}$/i.test(cand)) {
            traceHref = "/trace-console?traceId=" + encodeURIComponent(cand);
          }
        }
      }
      const target = traceHref.startsWith("/trace-console")
        ? traceHref + (traceHref.includes("?") ? "&" : "?") + "embed=1&theme=" + theme
        : traceHref;
      if (traceFrame.getAttribute("src") !== target) {
        if (bar) bar.style.display = "block";
        traceFrame.setAttribute("src", target);
      }
    } else if (isCockpit) {
      allFrames.forEach((f) => f && f.classList.remove("is-visible"));
      cockpitFrame.classList.add("is-visible");
      const targetTab = (href.match(/[?&]tab=([a-z]+)/) || [])[1] || "overview";
      let switched = false;
      if (cockpitFrame.dataset.loaded === "1") {
        try {
          if (cockpitFrame.contentWindow && typeof cockpitFrame.contentWindow.obshubCockpitTab === "function") {
            cockpitFrame.contentWindow.obshubCockpitTab(targetTab);
            switched = true;
          }
        } catch (_) {}
      }
      if (!switched) {
        const target = href + (href.includes("?") ? "&" : "?") + "embed=1&theme=" + theme;
        if (!cockpitFrame.getAttribute("src")) {
          if (bar) bar.style.display = "block";
          cockpitFrame.setAttribute("src", target);
        }
      }
    } else if (isLog) {
      allFrames.forEach((f) => f && f.classList.remove("is-visible"));
      logFrame.classList.add("is-visible");
      let navigated = false;
      if (logFrame.dataset.loaded === "1") {
        try {
          if (logFrame.contentWindow && typeof logFrame.contentWindow.obshubNavigate === "function") {
            navigated = Boolean(logFrame.contentWindow.obshubNavigate(href));
          }
        } catch (_) {}
      }
      if (!navigated) {
        const targetSrc = href + (href.includes("?") ? "&" : "?") + "embed=1&theme=" + theme;
        const curSrc = logFrame.getAttribute("src") || "";
        const normCurSrc = curSrc.replace("&defer=1", "");
        if (curSrc && (curSrc === targetSrc || normCurSrc === targetSrc) && logFrame.dataset.loaded !== "1") {
          logFrame.dataset.pendingHref = href;
          if (bar) bar.style.display = "block";
        } else {
          delete logFrame.dataset.pendingHref;
          logFrame.dataset.loaded = "0";
          if (bar) bar.style.display = "block";
          logFrame.setAttribute("src", targetSrc);
        }
      }
    } else {
      allFrames.forEach((f) => f && f.classList.remove("is-visible"));
      sslFrame.classList.add("is-visible");
      const target = href + (href.includes("?") ? "&" : "?") + "embed=1&theme=" + theme;
      if (!sslFrame.getAttribute("src")) {
        if (bar) bar.style.display = "block";
        sslFrame.setAttribute("src", target);
      }
    }

    syncIframeTheme();
    document.body.classList.add("obshub-embed-active");
    const sideEl = document.getElementById("#tailwind");
    if (sideEl) {
      sideEl.style.setProperty("--fc-sidemenu-item-active-bg", "transparent");
      sideEl.style.setProperty("--fc-sidemenu-item-active-text", "var(--fc-sidemenu-item-text)");
    }
    activeHref = href;
    const expectedHash = "#" + href;
    if (window.location.hash !== expectedHash) {
      try { history.replaceState(null, "", expectedHash); } catch (_) { window.location.hash = expectedHash; }
    }
    const baseHref = href.split("?")[0];
    let activeEl = null;
    document.querySelectorAll(".obshub-subitem").forEach((a) => {
      const matched = a.dataset.href === activeHref || (href.includes("?") && a.dataset.href === baseHref);
      a.classList.toggle("is-active", matched);
      if (matched) activeEl = a;
    });
    // Accordion: keep only the active ObsHub group expanded so native Nightingale menus remain visible
    if (activeEl) {
      const groupWrap = activeEl.closest(".obshub-group");
      if (groupWrap) {
        const gid = groupWrap.dataset.obshubGroup;
        collapseOtherGroups(gid);
        if (!groupWrap.classList.contains("is-open")) {
          openState[gid] = true;
          saveOpenState();
          groupWrap.classList.add("is-open");
          if (groupWrap.children[1]) groupWrap.children[1].style.height = "auto";
        }
      }
      if (typeof activeEl.scrollIntoView === "function") {
        activeEl.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
    }
  }

  function collapseOtherGroups(keepGroupId) {
    document.querySelectorAll(".obshub-group").forEach((wrap) => {
      const gid = wrap.dataset.obshubGroup;
      if (gid && gid !== keepGroupId && wrap.classList.contains("is-open")) {
        openState[gid] = false;
        wrap.classList.remove("is-open");
        if (wrap.children[1]) wrap.children[1].style.height = "0px";
      }
    });
    saveOpenState();
  }

  function hideEmbedded() {
    document.body.classList.remove("obshub-embed-active");
    const sideEl = document.getElementById("#tailwind");
    if (sideEl) {
      sideEl.style.removeProperty("--fc-sidemenu-item-active-bg");
      sideEl.style.removeProperty("--fc-sidemenu-item-active-text");
    }
    const pane = document.getElementById("obshub-pane");
    if (pane) pane.style.display = "none";
    activeHref = null;
    document.querySelectorAll(".obshub-subitem").forEach((a) => a.classList.remove("is-active"));
    if (window.location.hash && /^#\/(view|ssl-console|trace-console)/.test(window.location.hash)) {
      try { history.replaceState(null, "", window.location.pathname + window.location.search); } catch (_) {}
    }
  }

  function buildGroup(group) {
    const wrap = document.createElement("div");
    wrap.className = "w-full obshub-group" + (openState[group.id] ? " is-open" : "");
    wrap.dataset.obshubGroup = group.id;

    const header = document.createElement("div");
    header.className = "group flex h-8 cursor-pointer items-center justify-between rounded-md px-3 transition-colors duration-75 text-[var(--fc-sidemenu-item-text)] hover:bg-[var(--fc-sidemenu-item-hover-bg)]";
    header.innerHTML = `
      <div class="flex min-w-0 flex-1 items-center gap-2.5">
        <div class="inline-flex h-[16px] w-[16px] shrink-0 items-center justify-center text-[var(--fc-sidemenu-item-icon)] group-hover:text-[var(--fc-sidemenu-item-hover-text)]">${group.icon}</div>
        <span class="flex-1 text-left truncate text-[13px] leading-[18px] tracking-normal text-[var(--fc-sidemenu-item-text)] group-hover:text-[var(--fc-sidemenu-item-hover-text)]">${group.title}</span>
      </div>
      <span role="img" class="anticon shrink-0 transition text-[var(--fc-sidemenu-item-icon)] obshub-chev" style="font-size: 24px;">${CHEVRON_SVG}</span>
    `;

    const subWrap = document.createElement("div");
    subWrap.className = "mt-0 overflow-hidden transition-height";
    subWrap.style.height = openState[group.id] ? "auto" : "0px";

    const list = document.createElement("div");
    list.className = "ml-4 pl-3 pt-0.5 space-y-0.5 border-l border-fc-300/80";

    group.items.forEach((item) => {
      const a = document.createElement("a");
      a.className = "obshub-subitem group relative flex min-w-0 cursor-pointer items-center transition-colors duration-75 h-7 rounded-md w-full px-3 hover:bg-[var(--fc-sidemenu-item-hover-bg)]";
      a.href = "#" + item.href;
      a.dataset.href = item.href;
      a.innerHTML = `<span class="flex-1 text-left truncate text-[13px] leading-[18px] tracking-normal text-[var(--fc-sidemenu-subitem-text)] group-hover:text-[var(--fc-sidemenu-item-hover-text)]">${item.title}</span>`;
      a.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); showEmbedded(item.href); });
      list.appendChild(a);
    });

    subWrap.appendChild(list);
    header.addEventListener("click", (e) => {
      e.preventDefault(); e.stopPropagation();
      const nextOpen = !openState[group.id];
      if (nextOpen) collapseOtherGroups(group.id);
      openState[group.id] = nextOpen;
      saveOpenState();
      wrap.classList.toggle("is-open", openState[group.id]);
      subWrap.style.height = openState[group.id] ? "auto" : "0px";
    });

    wrap.appendChild(header);
    wrap.appendChild(subWrap);
    return wrap;
  }

  const ANCHOR_LABELS = new Set(["数据查询", "Explorer", "Data Query", "告警通知", "Alerting"]);
  const SCROLL_VIEWPORT_SELECTOR = "[data-radix-scroll-area-viewport]";
  let injectQueued = false;
  let bootPollTimer = null;

  /**
   * Locate the insertion anchor strictly inside Nightingale's Radix ScrollArea viewport.
   * Searching the whole `#tailwind` container can match `.side-menu-logo-row` (which also has `w-full`)
   * before native menus finish mounting, placing ObsHub groups inside an `overflow-hidden` parent
   * where expanded submenus get clipped and cannot scroll.
   */
  function findAnchor(side) {
    const viewport = side.querySelector(SCROLL_VIEWPORT_SELECTOR);
    if (!viewport) return null;

    // Prefer native menu groups inside `.side-menu-section-list` so ObsHub inherits spacing/padding
    const sectionList = viewport.querySelector(".side-menu-section-list") || viewport;
    const groups = Array.from(sectionList.querySelectorAll("div.w-full"));
    const primary = groups.find((g) => {
      if (!g.firstElementChild) return false;
      const txt = g.firstElementChild.textContent.trim();
      return ANCHOR_LABELS.has(txt);
    });
    if (primary) return primary;
    return groups.length > 0 ? groups[0] : null;
  }

  function inject() {
    syncAuthCookie();
    ensureUserProfile();
    ensureStyles();
    const side = document.getElementById("#tailwind");
    if (!side) return false;

    const existing = side.querySelector(".obshub-group");
    if (existing) {
      // Self-heal if an earlier injection landed outside the scrollable Radix viewport
      if (existing.closest(SCROLL_VIEWPORT_SELECTOR)) {
        if (bootPollTimer) { clearInterval(bootPollTimer); bootPollTimer = null; }
        return true;
      }
      side.querySelectorAll(".obshub-group").forEach((el) => el.remove());
    }

    const anchor = findAnchor(side);
    if (!anchor) return false;
    let cursor = anchor;
    getVisibleGroups().forEach((g) => {
      const el = buildGroup(g);
      cursor.insertAdjacentElement("afterend", el);
      cursor = el;
    });
    if (!side.dataset.obshubBound) {
      side.dataset.obshubBound = "1";
      side.addEventListener("click", (e) => {
        if (e.target.closest(".obshub-group")) return;
        const link = e.target.closest("a");
        const txt = (e.target.closest("a, div, button")?.textContent || "").trim();
        if ((link && (link.getAttribute("href") === "/landing" || link.getAttribute("href") === "/")) || txt === "首页" || txt === "Home") {
          e.preventDefault();
          e.stopPropagation();
          showEmbedded("/view/cockpit?tab=overview");
          return;
        }
        if (link) hideEmbedded();
      }, true);
    }
    if (bootPollTimer) { clearInterval(bootPollTimer); bootPollTimer = null; }
    if (!prewarmed) {
      const sched = window.requestIdleCallback || ((fn) => setTimeout(fn, 1200));
      sched(prewarmLogIframe, { timeout: 2500 });
    }
    const initHash = window.location.hash ? window.location.hash.slice(1) : "";
    if (!activeHref) {
      if (initHash.startsWith("/view/") || initHash.startsWith("/ssl-console") || initHash.startsWith("/trace-console")) {
        setTimeout(() => showEmbedded(initHash), 50);
      } else if (window.location.pathname === "/landing" || window.location.pathname === "/") {
        setTimeout(() => showEmbedded("/view/cockpit?tab=overview"), 50);
      }
    }
    return true;
  }

  function scheduleInject() {
    if (injectQueued) return;
    injectQueued = true;
    const run = () => { injectQueued = false; inject(); };
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(run);
    else setTimeout(run, 16);
  }

  // v0.3.18-opt: __OBSHUB_VER__ is replaced from root VERSION during gateway Docker build
  const OBSHUB_FAVICON_URL = "/image/obshub-favicon.svg?v=__OBSHUB_VER__";
  const OBSHUB_LOGO_VER = "v=__OBSHUB_VER__";
  let brandSyncTimer = null;

  function syncBrandTitle() {
    const title = (document.title || "").trim();
    if (!title || title === "Nightingale") {
      document.title = "ObsHub · 观澜";
    }
    const icons = Array.from(document.querySelectorAll('link[rel*="icon"]'));
    let matched = false;
    icons.forEach((el) => {
      if (el.getAttribute("href") === OBSHUB_FAVICON_URL) {
        matched = true;
      } else {
        el.parentNode && el.parentNode.removeChild(el);
      }
    });
    if (!matched && document.head) {
      const link = document.createElement("link");
      link.rel = "icon";
      link.type = "image/svg+xml";
      link.href = OBSHUB_FAVICON_URL;
      document.head.appendChild(link);
    }
    document.querySelectorAll('img[src*="/image/logo"], img[src*="/image/login-logo"]').forEach((img) => {
      const src = img.getAttribute("src") || "";
      if (src.indexOf(OBSHUB_LOGO_VER) === -1) {
        img.setAttribute("src", src.split("?")[0] + "?" + OBSHUB_LOGO_VER);
      }
    });
    // v0.3.18-opt: Scope TreeWalker strictly to sidebar + top header (avoid scanning large log/dashboard DOM)
    const roots = [];
    const side = document.getElementById("#tailwind");
    if (side) roots.push(side);
    document.querySelectorAll('header, .n9e-page-header, [class*="page-header"]').forEach((el) => {
      if (!side || !side.contains(el)) roots.push(el);
    });
    roots.forEach((root) => {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        const v = node.nodeValue;
        if (!v || (v.indexOf("Nightingale") === -1 && v.indexOf("预约交流") === -1)) continue;
        if (/Nightingale\s*AI/.test(v)) {
          node.nodeValue = v.replace(/Nightingale\s*AI/g, "ObsHub AI");
        } else if (v.indexOf("欢迎使用 Nightingale") !== -1) {
          node.nodeValue = v.replace(/欢迎使用 Nightingale/g, "欢迎使用 ObsHub（观澜）");
        } else if (v.indexOf("Welcome to Nightingale") !== -1) {
          node.nodeValue = v.replace(/Welcome to Nightingale/g, "Welcome to ObsHub");
        } else if (v.trim() === "预约交流") {
          const btn = node.parentElement && node.parentElement.closest("a, button");
          if (btn) btn.style.display = "none";
        }
      }
      root.querySelectorAll('a[href*="flashcat.cloud"], a[href*="ccfos/nightingale"]').forEach((a) => {
        const txt = (a.textContent || "").trim();
        if (txt.indexOf("问题") !== -1 || txt.indexOf("Issue") !== -1) {
          a.setAttribute("href", "https://github.com/wulongzhizhi/obshub/issues");
        } else if (txt.indexOf("文档") !== -1 || txt.indexOf("Doc") !== -1 || txt === "GitHub") {
          a.setAttribute("href", "https://github.com/wulongzhizhi/obshub");
        }
      });
    });
  }

  function scheduleBrandSync() {
    if (brandSyncTimer) return;
    brandSyncTimer = setTimeout(() => {
      brandSyncTimer = null;
      syncBrandTitle();
    }, 120);
  }

  syncBrandTitle();
  const titleEl = document.querySelector("title");
  if (titleEl) {
    new MutationObserver(scheduleBrandSync).observe(titleEl, { childList: true, characterData: true, subtree: true });
  }

  // 1) Observe DOM additions AND async i18n text updates (event-driven, zero polling)
  new MutationObserver(() => {
    scheduleInject();
    scheduleBrandSync();
  }).observe(document.documentElement, {
    childList: true,
    subtree: true,
    characterData: true,
  });

  // 2) Hook SPA history navigation (e.g. /login -> /landing or clicking native N9E menu)
  let lastN9ePath = window.location.pathname;
  ["pushState", "replaceState"].forEach((fn) => {
    const orig = history[fn];
    if (typeof orig === "function") {
      history[fn] = function () {
        const ret = orig.apply(this, arguments);
        if (window.location.pathname !== lastN9ePath) {
          lastN9ePath = window.location.pathname;
          if (lastN9ePath === "/landing" && !window.location.hash) {
            setTimeout(() => showEmbedded("/view/cockpit?tab=overview"), 80);
          } else if (activeHref) {
            hideEmbedded();
          }
        }
        setTimeout(syncBrandTitle, 80);
        setTimeout(scheduleInject, 60);
        setTimeout(scheduleInject, 300);
        setTimeout(() => { checkAlertSteward(false); checkAiDiagBar(false); }, 260);
        return ret;
      };
    }
  });
  window.addEventListener("popstate", () => {
    if (window.location.pathname !== lastN9ePath) {
      lastN9ePath = window.location.pathname;
      if (activeHref) hideEmbedded();
    }
    scheduleInject();
  });

  // 3) Short boot-time fallback polling (stops immediately once mounted or after 8s)
  let pollTicks = 0;
  bootPollTimer = setInterval(() => {
    pollTicks += 1;
    if (inject() || pollTicks >= 32) {
      clearInterval(bootPollTimer);
      bootPollTimer = null;
    }
  }, 250);

  function onBodyClassMutation() {
    if (activeHref && document.body && !document.body.classList.contains("obshub-embed-active")) {
      document.body.classList.add("obshub-embed-active");
    }
    syncIframeTheme();
  }

  if (document.body) {
    new MutationObserver(onBodyClassMutation).observe(document.body, { attributes: true, attributeFilter: ["class"] });
  } else {
    document.addEventListener("DOMContentLoaded", () => {
      if (document.body) {
        new MutationObserver(onBodyClassMutation).observe(document.body, { attributes: true, attributeFilter: ["class"] });
      }
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", scheduleInject);
  else scheduleInject();

  window.addEventListener("message", (e) => {
    if (e.origin !== window.location.origin) return;
    if (!e.data) return;
    if (e.data.type === "obshub-open-trace" && e.data.traceId) {
      showEmbedded("/trace-console?traceId=" + encodeURIComponent(String(e.data.traceId)));
    } else if (e.data.type === "obshub-open-logs" && e.data.href && (String(e.data.href).startsWith("/view/") || String(e.data.href).startsWith("/trace-console"))) {
      showEmbedded(String(e.data.href));
    } else if (e.data.type === "obshub-open-alert-wizard") {
      if (window.ObsHubAlertDrawer) window.ObsHubAlertDrawer.open(e.data.payload || {});
    } else if (e.data.type === "obshub-open-ai-diagnose") {
      if (window.ObsHubAiDiagDrawer) window.ObsHubAiDiagDrawer.openDiagnose(e.data.payload || {});
    } else if (e.data.type === "obshub-ssl-updated") {
      if (typeof pollLiveAlerts === "function") pollLiveAlerts(true);
    } else if (e.data.type === "obshub-envs-updated") {
      ["obshub-iframe-log", "obshub-iframe-cockpit", "obshub-iframe-trace"].forEach((id) => {
        const f = document.getElementById(id);
        if (f && f.contentWindow && f.contentWindow !== e.source) {
          try { f.contentWindow.postMessage({ type: "obshub-envs-updated" }, window.location.origin); } catch (_) {}
        }
      });
    }
  });

  window.addEventListener("hashchange", () => {
    const h = window.location.hash ? window.location.hash.slice(1) : "";
    if (h.startsWith("/view/") || h.startsWith("/ssl-console") || h.startsWith("/trace-console")) {
      showEmbedded(h);
    }
  });

  /* ========================================================================
   * Global Zero-Code Alert Drawer (window.ObsHubAlertDrawer) &
   * Smart Alert Steward Banner (✨ 智能告警管家) — v0.4.0 Phase 1C
   * ======================================================================== */
  function obshubApi(path, opts) {
    const tok = localStorage.getItem("access_token") || "";
    const headers = Object.assign({ Accept: "application/json" }, (opts && opts.headers) || {});
    if (tok) headers["Authorization"] = "Bearer " + tok;
    if (opts && opts.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
    return fetch(path, Object.assign({}, opts || {}, { headers })).then((r) =>
      r.json().catch(() => ({})).then((data) => ({ ok: r.ok, status: r.status, data }))
    );
  }

  function escHtml(s) {
    return String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  const drawerState = {
    meta: null,
    canWrite: true,
    baselineTimer: null,
    autoCloseTimer: null,
  };

  /* v0.4.3: 支持 actionHrefOrFn 为回调函数或 URL 字符串，修复点击 Toast「查看归档」误把函数源码当 URL 跳转的 Bug */
  function showGlobalToast(message, actionText, actionHrefOrFn) {
    ensureStyles();
    let el = document.getElementById("obshub-global-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "obshub-global-toast";
      document.body.appendChild(el);
    }
    el.innerHTML = "<span>" + escHtml(message) + "</span>" +
      (actionText && actionHrefOrFn ? '<a id="obshubToastAct">' + escHtml(actionText) + "</a>" : "");
    const act = document.getElementById("obshubToastAct");
    if (act) {
      act.onclick = (e) => {
        e.preventDefault();
        if (typeof actionHrefOrFn === "function") {
          try { actionHrefOrFn(); } catch (_) {}
          return;
        }
        hideEmbedded();
        if (window.location.pathname !== actionHrefOrFn) window.location.href = actionHrefOrFn;
      };
    }
    el.style.display = "flex";
    clearTimeout(el._t);
    el._t = setTimeout(() => { el.style.display = "none"; }, 4200);
  }

  function cancelDrawerAutoClose() {
    if (drawerState.autoCloseTimer) {
      clearTimeout(drawerState.autoCloseTimer);
      drawerState.autoCloseTimer = null;
      const btn = document.getElementById("oadSaveBtn");
      if (btn && drawerState.canWrite) {
        btn.disabled = false;
        btn.textContent = "保存并启用告警";
      }
    }
  }

  function renderSparklineSvg(points) {
    if (!points || points.length < 2) return "";
    const vals = points.map((p) => Number(p.value) || 0);
    const maxV = Math.max.apply(null, vals.concat([1]));
    const minV = Math.min.apply(null, vals.concat([0]));
    const span = Math.max(0.001, maxV - minV);
    const w = 220, h = 34;
    const coords = vals.map((v, i) => {
      const x = (i / (vals.length - 1)) * w;
      const y = h - 3 - ((v - minV) / span) * (h - 6);
      return x.toFixed(1) + "," + y.toFixed(1);
    });
    return '<svg width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + " " + h + '" style="display:block;margin-top:6px;"><polyline fill="none" stroke="#6c53b1" stroke-width="1.8" points="' + coords.join(" ") + '"/></svg>';
  }

  function ensureAlertDrawer() {
    let mask = document.getElementById("obshub-alert-mask");
    if (mask) return mask;
    ensureStyles();
    mask = document.createElement("div");
    mask.id = "obshub-alert-mask";
    mask.innerHTML = `
      <div id="obshub-alert-drawer" role="dialog" aria-label="一键配置零代码告警">
        <div class="oad-head">
          <h3 style="display:inline-flex;align-items:center;gap:7px;"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg><span>一键配告警（零代码向导）</span></h3>
          <div style="display:flex;align-items:center;gap:6px;">
            <button type="button" class="oad-btn" id="oadOpenWorkbenchBtn" style="height:28px;padding:0 10px;font-size:12px;">完整工作台 ↗</button>
            <button type="button" class="oad-btn" id="oadCloseBtn" style="height:28px;padding:0 10px;">✕</button>
          </div>
        </div>
        <div class="oad-body">
          <div class="oad-msg" id="oadMsg"></div>
          <div class="oad-field">
            <label for="oadIntent">1. 选择故障症状模板 *</label>
            <select id="oadIntent">
              <option value="process_down">业务/中间件进程停止 · 进程数为 0 (P1)</option>
              <option value="trace_error_rate">业务接口异常/5xx 比例过高 (%)</option>
              <option value="trace_p95_latency">业务接口 P95 响应变慢 (ms)</option>
              <option value="log_error_burst">业务日志 ERROR / 关键词激增 (条/5m)</option>
              <option value="host_resource_high">服务器 CPU / 内存 / 磁盘使用率超限 (%)</option>
              <option value="ssl_expiry_soon">SSL 证书剩余有效天数不足 (天)</option>
            </select>
          </div>
          <div class="oad-row2">
            <div class="oad-field">
              <label for="oadTarget" id="oadTargetLbl">2. 监控对象（服务/主机/域名）*</label>
              <input id="oadTarget" type="text" placeholder="例如 order-service" />
            </div>
            <div class="oad-field">
              <label for="oadEnv">运行环境（可选）</label>
              <input id="oadEnv" type="text" placeholder="留空表示全部环境，如 prod/test" />
            </div>
          </div>
          <div class="oad-field" id="oadExtraSpan" style="display:none;">
            <label for="oadSpanName">限定接口端点（可选）</label>
            <input id="oadSpanName" type="text" placeholder="例如 POST /api/orders/checkout" />
          </div>
          <div class="oad-field" id="oadExtraKw" style="display:none;">
            <label for="oadKeyword">异常关键词（可选，写入告警说明）</label>
            <input id="oadKeyword" type="text" placeholder="例如 DB lock wait timeout" />
          </div>
          <div class="oad-field" id="oadExtraMetric" style="display:none;">
            <label for="oadMetricKind">服务器资源项</label>
            <select id="oadMetricKind">
              <option value="cpu">CPU 使用率 (%)</option>
              <option value="mem">内存使用率 (%)</option>
              <option value="disk">磁盘使用率 (/ 与 /data %)</option>
            </select>
          </div>
          <div class="oad-baseline" id="oadBaselineBox">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
              <strong>📊 24 小时真实历史基线</strong>
              <button type="button" class="oad-btn" id="oadApplyBaseline" style="height:24px;padding:0 8px;font-size:11.5px;display:none;">应用建议阈值</button>
            </div>
            <div id="oadBaselineText" style="margin-top:4px;opacity:0.85;">填写监控对象后自动查询 VictoriaMetrics 过去 24h 基线…</div>
            <div id="oadBaselineChart"></div>
          </div>
          <div class="oad-row2">
            <div class="oad-field">
              <label for="oadThreshold">3. 告警阈值 <span id="oadUnit">(%)</span> *</label>
              <input id="oadThreshold" type="number" step="any" value="5" />
            </div>
            <div class="oad-field">
              <label for="oadDuration">持续时长（秒）</label>
              <input id="oadDuration" type="number" value="120" min="0" />
            </div>
          </div>
          <div class="oad-row2">
            <div class="oad-field">
              <label for="oadSeverity">告警级别</label>
              <select id="oadSeverity">
                <option value="1">P1 · 紧急故障</option>
                <option value="2" selected>P2 · 重要警告</option>
                <option value="3">P3 · 一般提示</option>
              </select>
            </div>
            <div class="oad-field">
              <label for="oadBusiGroup">归属业务组</label>
              <select id="oadBusiGroup"><option value="1">默认业务组 (#1)</option></select>
            </div>
          </div>
          <div class="oad-field">
            <label for="oadName">规则名称（留空自动生成）</label>
            <input id="oadName" type="text" placeholder="自动按业务与阈值生成规范名称" />
          </div>
          <div class="oad-field">
            <label style="display:flex;align-items:center;gap:7px;cursor:pointer;font-weight:500;">
              <input id="oadAiDiagnose" type="checkbox" checked style="width:15px;height:15px;margin:0;" />
              <span>触发告警时自动回调 AI 多维根因诊断（聚合指标 × ERROR 日志 × 异常 Trace）</span>
            </label>
          </div>
          <div class="oad-baseline" style="margin-bottom:13px;">
            <div style="font-weight:700;margin-bottom:8px;">4. 分级受控自愈策略（白名单剧本 · 留证优先）</div>
            <div class="oad-row2">
              <div class="oad-field" style="margin-bottom:8px;">
                <label for="oadHealLevel">自愈等级</label>
                <select id="oadHealLevel">
                  <option value="" selected>不绑定自愈（仅告警通知）</option>
                  <option value="L1">L1 · 仅 AI 诊断（不改状态）</option>
                  <option value="L2">L2 · 低风险自动留证自愈</option>
                  <option value="L3">L3 · 生成方案待人工一键审批</option>
                </select>
              </div>
              <div class="oad-field" id="oadHealPbWrap" style="margin-bottom:8px;display:none;">
                <label for="oadHealPlaybook">白名单自愈剧本</label>
                <select id="oadHealPlaybook">
                  <option value="disk_safe_cleanup">磁盘安全清理 (L2/L3)</option>
                  <option value="container_forensic_restart">无状态容器留证重启 (L2/L3)</option>
                  <option value="collector_self_recover">采集器自恢复 (L2/L3)</option>
                  <option value="gateway_ip_rate_limit">异常 IP 临时限流 (仅 L3)</option>
                </select>
              </div>
            </div>
            <div id="oadHealParamsWrap" style="display:none;">
              <div class="oad-row2">
                <div class="oad-field" style="margin-bottom:6px;">
                  <label for="oadHealHost">目标宿主机 / 来源 IP</label>
                  <input id="oadHealHost" type="text" placeholder="宿主机 ident（限流剧本填来源 IP）" />
                </div>
                <div class="oad-field" style="margin-bottom:6px;">
                  <label for="oadHealArg">目录 / 容器名 / 采集器</label>
                  <input id="oadHealArg" type="text" placeholder="如 /data/logs 或容器名或 vector" />
                </div>
              </div>
              <div style="font-size:11px;opacity:0.78;">自动启用：前置现场留证 + 15m 单目标冷却锁 + 30% 集群爆炸半径熔断保护</div>
            </div>
          </div>
          <div class="oad-field">
            <details id="oadPromDetails">
              <summary style="cursor:pointer;font-size:12px;opacity:0.85;">展开查看自动编译的 PromQL（高级预览）</summary>
              <div class="oad-prom" id="oadPromPreview">等待填写监控对象…</div>
            </details>
          </div>
        </div>
        <div class="oad-foot">
          <button type="button" class="oad-btn" id="oadCancelBtn">取消</button>
          <button type="button" class="oad-btn oad-btn-primary" id="oadSaveBtn">保存并启用告警</button>
        </div>
      </div>
    `;
    document.body.appendChild(mask);

    mask.addEventListener("click", (e) => { if (e.target === mask) window.ObsHubAlertDrawer.close(); });
    document.getElementById("oadCloseBtn").onclick = () => window.ObsHubAlertDrawer.close();
    document.getElementById("oadCancelBtn").onclick = () => window.ObsHubAlertDrawer.close();
    document.getElementById("oadOpenWorkbenchBtn").onclick = () => {
      const p = collectPayload();
      const qs = new URLSearchParams();
      if (p.intent) qs.set("intent", p.intent);
      if (p.target_name) qs.set("target_name", p.target_name);
      if (p.env) qs.set("env", p.env);
      if (p.span_name) qs.set("span_name", p.span_name);
      if (p.keyword) qs.set("keyword", p.keyword);
      if (p.metric_kind && p.intent === "host_resource_high") qs.set("metric_kind", p.metric_kind);
      window.ObsHubAlertDrawer.close();
      const qStr = qs.toString();
      showEmbedded("/view/alert-wizard" + (qStr ? "?" + qStr : ""));
    };

    const syncIntentFields = (resetDefault) => {
      const intent = document.getElementById("oadIntent").value;
      const units = { process_down: "(个)", trace_error_rate: "(%)", trace_p95_latency: "(ms)", log_error_burst: "(条/5m)", host_resource_high: "(%)", ssl_expiry_soon: "(天)" };
      const defaults = { process_down: 0, trace_error_rate: 5, trace_p95_latency: 500, log_error_burst: 20, host_resource_high: 85, ssl_expiry_soon: 15 };
      const labels = { process_down: "2. 业务/中间件服务名 *", trace_error_rate: "2. 业务服务名 *", trace_p95_latency: "2. 业务服务名 *", log_error_burst: "2. 业务服务 / 日志库 *", host_resource_high: "2. 服务器主机名 (ident) *", ssl_expiry_soon: "2. SSL 域名（* 表示全部）*" };
      document.getElementById("oadUnit").textContent = units[intent] || "";
      document.getElementById("oadTargetLbl").textContent = labels[intent] || "2. 监控对象 *";
      if (resetDefault && defaults[intent] !== undefined) {
        document.getElementById("oadThreshold").value = String(defaults[intent]);
        if (intent === "process_down") {
          document.getElementById("oadSeverity").value = "1";
          document.getElementById("oadDuration").value = "60";
        }
      }
      document.getElementById("oadExtraSpan").style.display = (intent === "trace_error_rate" || intent === "trace_p95_latency") ? "block" : "none";
      document.getElementById("oadExtraKw").style.display = intent === "log_error_burst" ? "block" : "none";
      document.getElementById("oadExtraMetric").style.display = intent === "host_resource_high" ? "block" : "none";
    };

    const collectPayload = () => ({
      intent: document.getElementById("oadIntent").value,
      target_name: document.getElementById("oadTarget").value.trim(),
      env: document.getElementById("oadEnv").value.trim(),
      host: drawerState.hostHint || "",
      span_name: document.getElementById("oadSpanName").value.trim(),
      keyword: document.getElementById("oadKeyword").value.trim(),
      metric_kind: document.getElementById("oadMetricKind").value,
      threshold: document.getElementById("oadThreshold").value,
      duration_sec: Number(document.getElementById("oadDuration").value || 120),
      severity: Number(document.getElementById("oadSeverity").value || 2),
      busi_group_id: Number(document.getElementById("oadBusiGroup").value || 1),
      name: document.getElementById("oadName").value.trim(),
      ai_diagnose_enabled: Boolean(document.getElementById("oadAiDiagnose") && document.getElementById("oadAiDiagnose").checked),
      ...(() => {
        const hl = (document.getElementById("oadHealLevel") || {}).value || "";
        if (!hl) return {};
        const pb = (document.getElementById("oadHealPlaybook") || {}).value || "";
        const hHost = ((document.getElementById("oadHealHost") || {}).value || "").trim();
        const hArg = ((document.getElementById("oadHealArg") || {}).value || "").trim();
        const tgt = document.getElementById("oadTarget").value.trim();
        let hp = {};
        if (hl !== "L1") {
          if (pb === "disk_safe_cleanup") hp = { host: hHost || tgt, target_dir: hArg || "/data/logs", retain_days: 7, clean_tmp: true };
          else if (pb === "container_forensic_restart") hp = { host: hHost || tgt, container_name: hArg || tgt, tail_lines: 300 };
          else if (pb === "collector_self_recover") hp = { host: hHost || tgt, agent_service: (hArg === "categraf" || hArg === "both") ? hArg : "vector" };
          else if (pb === "gateway_ip_rate_limit") hp = { source_ip: hHost, rate_rps: 20, ttl_minutes: 30 };
        }
        return { heal_level: hl, heal_playbook_id: hl === "L1" ? "" : pb, heal_params: hp };
      })(),
    });

    const refreshPreview = () => {
      const p = collectPayload();
      if (!p.target_name) {
        document.getElementById("oadPromPreview").textContent = "请填写监控对象后自动生成 PromQL";
        return;
      }
      obshubApi("/rd/wizard/alert-preview", { method: "POST", body: JSON.stringify(p) }).then(({ ok, data }) => {
        document.getElementById("oadPromPreview").textContent = ok && data.prom_ql ? data.prom_ql : (data.error || "预览失败");
      });
    };

    const refreshBaseline = (autoFill) => {
      clearTimeout(drawerState.baselineTimer);
      drawerState.baselineTimer = setTimeout(() => {
        const p = collectPayload();
        const textEl = document.getElementById("oadBaselineText");
        const chartEl = document.getElementById("oadBaselineChart");
        const applyBtn = document.getElementById("oadApplyBaseline");
        if (!p.target_name) {
          textEl.textContent = "填写监控对象后自动查询过去 24h VictoriaMetrics 历史基线…";
          chartEl.innerHTML = "";
          applyBtn.style.display = "none";
          return;
        }
        textEl.textContent = "正在查询过去 24h 历史指标基线…";
        const qs = new URLSearchParams({
          intent: p.intent, target_name: p.target_name, env: p.env,
          span_name: p.span_name, metric_kind: p.metric_kind, keyword: p.keyword,
        });
        obshubApi("/rd/wizard/alert-baseline?" + qs.toString()).then(({ ok, data }) => {
          if (!ok) {
            textEl.textContent = "基线查询暂不可用，请手动设置阈值";
            chartEl.innerHTML = "";
            applyBtn.style.display = "none";
            return;
          }
          textEl.textContent = data.message || "";
          chartEl.innerHTML = data.has_history ? renderSparklineSvg(data.points) : "";
          if (data.recommended_threshold !== undefined && data.recommended_threshold !== null) {
            if (autoFill) document.getElementById("oadThreshold").value = String(data.recommended_threshold);
            applyBtn.style.display = "inline-block";
            applyBtn.textContent = "应用建议 " + data.recommended_threshold + (data.unit || "");
            applyBtn.onclick = () => {
              document.getElementById("oadThreshold").value = String(data.recommended_threshold);
              refreshPreview();
            };
          } else {
            applyBtn.style.display = "none";
          }
          refreshPreview();
        });
      }, 220);
    };

    document.getElementById("oadIntent").addEventListener("change", () => {
      cancelDrawerAutoClose();
      syncIntentFields(true);
      refreshBaseline(true);
    });
    ["oadTarget", "oadEnv", "oadSpanName", "oadKeyword", "oadMetricKind"].forEach((id) => {
      document.getElementById(id).addEventListener("input", () => {
        cancelDrawerAutoClose();
        refreshBaseline(true);
      });
    });
    ["oadThreshold", "oadDuration", "oadSeverity", "oadName"].forEach((id) => {
      document.getElementById(id).addEventListener("input", () => {
        cancelDrawerAutoClose();
        refreshPreview();
      });
    });

    const syncHealUi = () => {
      const hl = document.getElementById("oadHealLevel").value;
      const pbSel = document.getElementById("oadHealPlaybook");
      const showPb = hl === "L2" || hl === "L3";
      document.getElementById("oadHealPbWrap").style.display = showPb ? "block" : "none";
      document.getElementById("oadHealParamsWrap").style.display = showPb ? "block" : "none";
      if (showPb && pbSel.value === "gateway_ip_rate_limit" && hl === "L2") {
        document.getElementById("oadHealLevel").value = "L3";
      }
    };
    document.getElementById("oadHealLevel").addEventListener("change", () => { cancelDrawerAutoClose(); syncHealUi(); });
    document.getElementById("oadHealPlaybook").addEventListener("change", () => { cancelDrawerAutoClose(); syncHealUi(); });

    document.getElementById("oadSaveBtn").onclick = () => {
      cancelDrawerAutoClose();
      const msgEl = document.getElementById("oadMsg");
      if (!drawerState.canWrite) {
        msgEl.className = "oad-msg is-warn";
        msgEl.textContent = "权限不足：当前只读账号无权创建或修改告警规则，请联系管理员授权。";
        return;
      }
      const p = collectPayload();
      if (!p.target_name) {
        msgEl.className = "oad-msg is-err";
        msgEl.textContent = "请先填写监控对象名称";
        return;
      }
      const btn = document.getElementById("oadSaveBtn");
      btn.disabled = true;
      btn.textContent = "保存中…";
      obshubApi("/rd/wizard/alerts", { method: "POST", body: JSON.stringify(p) }).then(({ ok, data }) => {
        if (!ok) {
          btn.disabled = !drawerState.canWrite;
          btn.textContent = "保存并启用告警";
          msgEl.className = "oad-msg is-err";
          msgEl.textContent = data.error || "保存告警规则失败";
          return;
        }
        const okText = (data.action === "updated" ? "已更新现有告警规则：" : "已创建并启用告警规则：") + (data.name || "");
        msgEl.className = "oad-msg is-ok";
        msgEl.innerHTML = escHtml(okText) + ' <a href="/alert-rules" style="color:inherit;text-decoration:underline;margin-left:6px;font-weight:600;">查看规则 ↗</a>';
        btn.disabled = false;
        btn.textContent = "已保存（1.5s 后关闭）";
        checkAlertSteward(true);
        drawerState.autoCloseTimer = setTimeout(() => {
          drawerState.autoCloseTimer = null;
          window.ObsHubAlertDrawer.close();
          showGlobalToast(okText, "查看告警规则 ↗", "/alert-rules");
        }, 1500);
      });
    };

    mask._syncIntentFields = syncIntentFields;
    mask._refreshBaseline = refreshBaseline;
    mask._refreshPreview = refreshPreview;
    return mask;
  }

  window.ObsHubAlertDrawer = {
    open(ctx) {
      cancelDrawerAutoClose();
      const c = ctx || {};
      const mask = ensureAlertDrawer();
      const saveBtnInit = document.getElementById("oadSaveBtn");
      if (saveBtnInit) saveBtnInit.textContent = "保存并启用告警";
      const msgEl = document.getElementById("oadMsg");
      msgEl.className = "oad-msg";
      msgEl.textContent = "";

      if (c.intent) document.getElementById("oadIntent").value = c.intent;
      drawerState.hostHint = c.intent === "process_down" ? (c.host || "") : "";
      document.getElementById("oadTarget").value = c.target_name || c.service_name || c.host || c.domain || "";
      document.getElementById("oadEnv").value = c.env || "";
      document.getElementById("oadSpanName").value = c.span_name || "";
      document.getElementById("oadKeyword").value = c.keyword || "";
      if (c.metric_kind) document.getElementById("oadMetricKind").value = c.metric_kind;
      document.getElementById("oadName").value = "";

      mask._syncIntentFields(true);
      mask.classList.add("is-open");

      obshubApi("/rd/wizard/alert-meta").then(({ ok, data }) => {
        if (!ok || !data) return;
        drawerState.meta = data;
        drawerState.canWrite = data.can_write !== false;
        const bgSel = document.getElementById("oadBusiGroup");
        if (Array.isArray(data.busi_groups) && data.busi_groups.length) {
          bgSel.innerHTML = data.busi_groups.map((g) => '<option value="' + g.id + '">' + escHtml(g.name) + " (#" + g.id + ")</option>").join("");
        }
        const saveBtn = document.getElementById("oadSaveBtn");
        saveBtn.disabled = !drawerState.canWrite;
        if (!drawerState.canWrite) {
          msgEl.className = "oad-msg is-warn";
          msgEl.textContent = "权限不足：当前为只读账号，仅支持预览 24h 基线与 PromQL，不可创建或修改告警规则。";
        }
      });

      mask._refreshBaseline(true);
      mask._refreshPreview();
    },
    close() {
      cancelDrawerAutoClose();
      const mask = document.getElementById("obshub-alert-mask");
      if (mask) mask.classList.remove("is-open");
    },
  };

  const STEWARD_SNOOZE_KEY = "obshub_alert_steward_snooze_until";
  const ALERT_ROUTES_RE = /^\/(alert-cur-events|alert-his-events|alert-rules|alert-mutes|alert-subscribes)(\/|$)/;
  let stewardFetching = false;

  function isStewardSnoozed() {
    try {
      const until = Number(localStorage.getItem(STEWARD_SNOOZE_KEY) || "0");
      return until > Date.now();
    } catch (_) { return false; }
  }

  function hideStewardBanner() {
    const el = document.getElementById("obshub-steward-banner");
    if (el) el.style.display = "none";
  }

  function checkAlertSteward(force) {
    if (activeHref) { hideStewardBanner(); return; }
    if (!ALERT_ROUTES_RE.test(window.location.pathname || "")) { hideStewardBanner(); return; }
    if (!force && isStewardSnoozed()) { hideStewardBanner(); return; }
    if (!localStorage.getItem("access_token")) return;
    if (stewardFetching) return;
    stewardFetching = true;
    obshubApi("/rd/wizard/uncovered-assets").then(({ ok, data }) => {
      stewardFetching = false;
      if (!ok || !data || !data.uncovered_count) { hideStewardBanner(); return; }
      const content = document.querySelector("#root > div > div.content");
      if (!content) return;
      ensureStyles();
      let banner = document.getElementById("obshub-steward-banner");
      if (!banner) {
        banner = document.createElement("div");
        banner.id = "obshub-steward-banner";
        content.insertBefore(banner, content.firstChild);
      }
      const allAssets = []
        .concat((data.uncovered_services || []).map((s) => ({ target_type: "service", target_name: s.name, env: s.env || "", label: "业务 · " + s.name })))
        .concat((data.uncovered_hosts || []).map((h) => ({ target_type: "host", target_name: h.name, env: "", label: "主机 · " + h.name })));

      const canWrite = data.can_write !== false;
      banner.innerHTML = `
        <div class="osb-top">
          <div>
            <strong style="display:inline-flex;align-items:center;gap:5px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg><span>智能告警管家</span></strong>：检测到 <strong>${data.uncovered_count}</strong> 个已接入资产尚未配置核心告警（${(data.uncovered_services || []).length} 个业务，${(data.uncovered_hosts || []).length} 台主机），建议立即开启标准防护包避免“无告警裸奔”。
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            ${canWrite
              ? '<button type="button" class="oad-btn oad-btn-primary" id="osbEnablePackBtn" style="height:28px;padding:0 12px;font-size:12px;">一键开启标准防护包</button>'
              : '<span style="font-size:11.5px;opacity:0.75;">（只读账号无权一键开通）</span>'}
            <button type="button" class="oad-btn" id="osbSnoozeBtn" style="height:28px;padding:0 10px;font-size:12px;">7 天内不再提示</button>
            <button type="button" class="oad-btn" id="osbCloseBtn" style="height:28px;padding:0 8px;font-size:12px;">✕</button>
          </div>
        </div>
        <div class="osb-chips" id="osbChips">
          ${allAssets.slice(0, 12).map((a, idx) =>
            '<label class="osb-chip"><input type="checkbox" checked data-idx="' + idx + '" />' + escHtml(a.label) + "</label>"
          ).join("")}
        </div>
        <div class="oad-msg" id="osbInlineMsg" style="margin-top:8px;margin-bottom:0;"></div>
      `;
      banner.style.display = "block";
      document.getElementById("osbCloseBtn").onclick = hideStewardBanner;
      document.getElementById("osbSnoozeBtn").onclick = () => {
        try { localStorage.setItem(STEWARD_SNOOZE_KEY, String(Date.now() + 7 * 86400 * 1000)); } catch (_) {}
        hideStewardBanner();
      };
      const enableBtn = document.getElementById("osbEnablePackBtn");
      if (enableBtn) {
        enableBtn.onclick = () => {
          const picked = [];
          banner.querySelectorAll('#osbChips input[type="checkbox"]:checked').forEach((chk) => {
            const item = allAssets[Number(chk.dataset.idx)];
            if (item) picked.push(item);
          });
          if (!picked.length) return;
          const inlineMsg = document.getElementById("osbInlineMsg");
          if (inlineMsg) { inlineMsg.className = "oad-msg"; inlineMsg.textContent = ""; }
          enableBtn.disabled = true;
          enableBtn.textContent = "正在开通…";
          obshubApi("/rd/wizard/alerts/pack", { method: "POST", body: JSON.stringify({ targets: picked }) }).then(({ ok: pOk, data: pData }) => {
            if (!pOk) {
              enableBtn.disabled = false;
              enableBtn.textContent = "一键开启标准防护包";
              if (inlineMsg) {
                inlineMsg.className = "oad-msg is-err";
                inlineMsg.textContent = "开通失败：" + (pData.error || "请检查夜莺服务状态");
              }
              return;
            }
            banner.innerHTML = '<div class="osb-top"><div><strong>标准防护包已生效</strong>：新建 ' + (pData.created || 0) + " 条、更新 " + (pData.updated || 0) + ' 条告警规则（幂等不重复）。</div><button type="button" class="oad-btn" id="osbDoneClose" style="height:26px;padding:0 8px;">✕</button></div>';
            document.getElementById("osbDoneClose").onclick = hideStewardBanner;
          });
        };
      }
    }).catch(() => { stewardFetching = false; });
  }

  /* ========================================================================
   * Global AI Contextual Alert Diagnosis Drawer (window.ObsHubAiDiagDrawer)
   * & Alert Page AI Diagnosis Strip — v0.4.0 Phase 2
   * ======================================================================== */
  const AI_ICON_SVG = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a4 4 0 0 1 4 4v1h1a3 3 0 0 1 3 3v2a3 3 0 0 1-3 3h-1v1a4 4 0 0 1-8 0v-1H7a3 3 0 0 1-3-3v-2a3 3 0 0 1 3-3h1V6a4 4 0 0 1 4-4z"/><circle cx="9.5" cy="11.5" r="1"/><circle cx="14.5" cy="11.5" r="1"/></svg>';
  const SHIELD_ICON_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>';
  const LINK_ICON_SVG = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>';

  const aiDiagState = {
    currentRecord: null,
    lastRequest: null,
    fetchingBar: false,
  };

  function fmtEpoch(sec) {
    if (!sec) return "-";
    try {
      const d = new Date(Number(sec) * 1000);
      const pad = (n) => String(n).padStart(2, "0");
      return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " +
        pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
    } catch (_) { return String(sec); }
  }

  function ensureAiDiagDrawer() {
    let mask = document.getElementById("obshub-ai-diag-mask");
    if (mask) return mask;
    ensureStyles();
    mask = document.createElement("div");
    mask.id = "obshub-ai-diag-mask";
    mask.innerHTML = `
      <div id="obshub-ai-diag-drawer" role="dialog" aria-label="AI 告警多维根因诊断">
        <div class="oad-head">
          <h3 style="display:inline-flex;align-items:center;gap:7px;">${AI_ICON_SVG}<span id="aidTitle">AI 告警多维根因诊断</span></h3>
          <div style="display:flex;gap:6px;align-items:center;">
            <button type="button" class="oad-btn" id="aidListBtn" style="height:28px;padding:0 10px;font-size:12px;">历史记录</button>
            <button type="button" class="oad-btn" id="aidNewBtn" style="height:28px;padding:0 10px;font-size:12px;">发起诊断</button>
            <button type="button" class="oad-btn" id="aidCloseBtn" style="height:28px;padding:0 10px;">✕</button>
          </div>
        </div>
        <div class="oad-body" id="aidBody"></div>
        <div class="oad-foot" id="aidFoot">
          <button type="button" class="oad-btn" id="aidFootClose">关闭</button>
          <div style="display:flex;gap:8px;align-items:center;" id="aidFootActions"></div>
        </div>
      </div>
    `;
    document.body.appendChild(mask);
    mask.addEventListener("click", (e) => { if (e.target === mask) window.ObsHubAiDiagDrawer.close(); });
    document.getElementById("aidCloseBtn").onclick = () => window.ObsHubAiDiagDrawer.close();
    document.getElementById("aidFootClose").onclick = () => window.ObsHubAiDiagDrawer.close();
    document.getElementById("aidListBtn").onclick = () => window.ObsHubAiDiagDrawer.openList();
    document.getElementById("aidNewBtn").onclick = () => renderAiDiagForm({});
    return mask;
  }

  function openEmbeddedFromDrawer(path) {
    window.ObsHubAiDiagDrawer.close();
    if (path && (path.startsWith("/view/") || path.startsWith("/trace-console") || path.startsWith("/ssl-console"))) {
      showEmbedded(path);
    }
  }

  function renderAiDiagRecord(rec) {
    aiDiagState.currentRecord = rec;
    const body = document.getElementById("aidBody");
    const footActions = document.getElementById("aidFootActions");
    if (!body) return;
    document.getElementById("aidTitle").textContent = "AI 根因诊断 · " + (rec.target_name || rec.rule_name || "");

    const statusBadge = rec.cached
      ? '<span class="oadb-pill is-ai">5m 防抖缓存命中 (' + (rec.cache_age_sec || 0) + 's前)</span>'
      : rec.llm_used
        ? '<span class="oadb-pill is-ok">LLM 根因分析 · ' + escHtml((rec.llm_provider || "AI") + (rec.llm_model ? " / " + rec.llm_model : "")) + "</span>"
        : '<span class="oadb-pill is-deg">确定性三态证据卡（无损降级）</span>';

    const sevBadge = '<span class="oadb-pill ' + (rec.severity === 1 ? "is-err" : rec.severity === 2 ? "is-deg" : "is-ai") + '">P' + (rec.severity || 2) + "</span>";
    const redactBadge = '<span class="oadb-pill is-ai" title="敏感凭据已于出站前本地强制脱敏">' + SHIELD_ICON_SVG + " 本地脱敏 " + (rec.redaction_count || 0) + " 处</span>";

    const ev = rec.evidence || {};
    const links = rec.evidence_links || {};
    const metricsItems = (ev.metrics && ev.metrics.items) || [];
    const topErrors = (ev.logs && ev.logs.top_errors) || [];
    const topTraces = (ev.traces && ev.traces.top_traces) || [];
    const causes = rec.probable_causes || [];
    const actions = rec.recommended_actions || [];
    const deliveries = rec.webhook_delivery || [];

    const confLabel = (c) => c === "high" ? "高置信" : (c === "low" ? "低置信" : "中置信");
    const confCls = (c) => c === "high" ? "is-err" : (c === "low" ? "is-ai" : "is-deg");

    body.innerHTML = `
      <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:10px;">
        ${sevBadge} ${statusBadge} ${redactBadge}
        <span style="font-size:11.5px;opacity:0.72;margin-left:auto;">耗时 ${rec.latency_ms || 0} ms</span>
      </div>
      ${rec.degrade_reason ? '<div class="oad-msg is-warn" style="display:block;margin-bottom:10px;">' + escHtml(rec.degrade_reason) + "</div>" : ""}

      <div class="aid-sec">
        <h4>核心诊断结论</h4>
        <div style="font-size:13px;line-height:1.55;font-weight:500;">${escHtml(rec.summary || "暂无摘要")}</div>
        <div style="margin-top:8px;font-size:11.5px;opacity:0.78;display:flex;flex-wrap:wrap;gap:12px;">
          <span>规则：<strong>${escHtml(rec.rule_name || "-")}</strong></span>
          <span>对象：<strong>${escHtml(rec.target_name || "-")}</strong>${rec.env ? " (" + escHtml(rec.env) + ")" : ""}</span>
          <span>时间窗：${escHtml(fmtEpoch(rec.window_start))} ~ ${escHtml(fmtEpoch(rec.window_end))}</span>
        </div>
        <div style="margin-top:10px;display:flex;flex-wrap:wrap;gap:7px;">
          ${links.log_path ? '<button type="button" class="aid-link-btn" data-embed="' + escHtml(links.log_path) + '">' + LINK_ICON_SVG + "查看异常日志时间线</button>" : ""}
          ${links.trace_path ? '<button type="button" class="aid-link-btn" data-embed="' + escHtml(links.trace_path) + '">' + LINK_ICON_SVG + "查看调用链瀑布图</button>" : ""}
          ${links.cockpit_path ? '<button type="button" class="aid-link-btn" data-embed="' + escHtml(links.cockpit_path) + '">' + LINK_ICON_SVG + "打开监控驾驶舱</button>" : ""}
        </div>
      </div>

      <div class="aid-sec">
        <h4>可能根因定位（${causes.length}）</h4>
        ${causes.length ? causes.map((c) => `
          <div class="aid-cause">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px;">
              <strong style="font-size:12.5px;">${escHtml(c.title || "疑似根因")}</strong>
              <span class="oadb-pill ${confCls(c.confidence)}">${confLabel(c.confidence)}</span>
            </div>
            <div style="font-size:12px;line-height:1.5;opacity:0.9;">${escHtml(c.detail || "")}</div>
            ${c.evidence ? '<div style="margin-top:4px;font-size:11.5px;opacity:0.72;">依据：' + escHtml(c.evidence) + "</div>" : ""}
          </div>
        `).join("") : '<div style="font-size:12px;opacity:0.7;">暂无明确根因条目</div>'}
      </div>

      <div class="aid-sec">
        <h4>建议排查与处置步骤</h4>
        <ol style="margin:0;padding-left:18px;font-size:12.5px;line-height:1.6;">
          ${actions.map((a) => "<li>" + escHtml(a) + "</li>").join("")}
        </ol>
      </div>

      <div class="aid-sec">
        <h4>三态关联证据（[T - 3m, T + 1m]）</h4>
        <div style="font-size:12px;font-weight:600;margin:4px 0 6px;">1. 黄金指标波动（${metricsItems.length} 项）</div>
        ${metricsItems.length ? '<div class="aid-kpi-grid">' + metricsItems.map((m) => `
          <div class="aid-kpi">
            <div style="font-size:11px;opacity:0.75;">${escHtml(m.label)}</div>
            <div style="font-size:15px;font-weight:700;margin-top:2px;">峰值 ${escHtml(String(m.peak))}${escHtml(m.unit || "")}</div>
            <div style="font-size:11px;opacity:0.7;">均值 ${escHtml(String(m.avg))} · 最新 ${escHtml(String(m.latest))}</div>
          </div>
        `).join("") + "</div>" : '<div style="font-size:12px;opacity:0.68;margin-bottom:6px;">窗口内暂无关联 VictoriaMetrics 指标样本</div>'}

        <div style="font-size:12px;font-weight:600;margin:10px 0 6px;">2. Top ERROR/WARN 去重日志（${topErrors.length} 类 / 共 ${(ev.logs && ev.logs.total_matched) || 0} 条）</div>
        ${topErrors.length ? topErrors.slice(0, 5).map((g) => `
          <div class="aid-log-item">
            <div style="display:flex;justify-content:space-between;gap:6px;margin-bottom:3px;color:#a5b4fc;">
              <span>[${escHtml(g.level)}] ×${g.count || 1} ${g.store_name ? "· " + escHtml(g.store_name) : ""}</span>
              <span>${escHtml((g.last_ts || "").slice(11, 19))}</span>
            </div>
            <div>${escHtml(String(g.sample_message || "").slice(0, 260))}</div>
          </div>
        `).join("") : '<div style="font-size:12px;opacity:0.68;margin-bottom:6px;">窗口内未检索到 ERROR / WARN 日志</div>'}

        <div style="font-size:12px;font-weight:600;margin:10px 0 6px;">3. 异常 / 慢调用链 Trace（${topTraces.length} 条）</div>
        ${topTraces.length ? topTraces.map((t) => `
          <div class="aid-cause" style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
            <div style="min-width:0;">
              <div style="font-size:12px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
                ${t.has_error ? '<span class="oadb-pill is-err" style="margin-right:5px;">ERROR</span>' : ""}
                ${escHtml(t.root_operation || t.trace_id)}
              </div>
              <div style="font-size:11px;opacity:0.72;margin-top:2px;">TraceID: ${escHtml(t.trace_id)} · ${t.duration_ms}ms · ${t.span_count} spans</div>
            </div>
            <button type="button" class="aid-link-btn" data-embed="${escHtml(t.trace_url || ("/trace-console?traceId=" + encodeURIComponent(t.trace_id)))}">${LINK_ICON_SVG}瀑布图</button>
          </div>
        `).join("") : '<div style="font-size:12px;opacity:0.68;">窗口内暂无关联 Jaeger 异常调用链</div>'}
      </div>

      ${deliveries.length ? `
        <div class="aid-sec">
          <h4>通知卡片回推状态</h4>
          <div style="display:flex;flex-wrap:wrap;gap:6px;">
            ${deliveries.map((d) => '<span class="oadb-pill ' + (d.ok ? "is-ok" : "is-err") + '">' + escHtml(d.kind) + ": " + (d.ok ? "已推送" : escHtml(d.detail || "失败")) + "</span>").join("")}
          </div>
        </div>
      ` : ""}
    `;

    body.querySelectorAll("[data-embed]").forEach((btn) => {
      btn.onclick = () => openEmbeddedFromDrawer(btn.getAttribute("data-embed"));
    });

    footActions.innerHTML =
      '<button type="button" class="oad-btn" id="aidOpenAlertBtn">一键配告警</button>' +
      '<button type="button" class="oad-btn oad-btn-primary" id="aidForceBtn">重新诊断（跳过缓存）</button>';
    document.getElementById("aidOpenAlertBtn").onclick = () => {
      window.ObsHubAiDiagDrawer.close();
      if (window.ObsHubAlertDrawer) {
        window.ObsHubAlertDrawer.open({
          target_name: rec.target_name || "",
          env: rec.env || "",
          intent: rec.target_type === "host" ? "host_resource_high" : "trace_error_rate",
        });
      }
    };
    document.getElementById("aidForceBtn").onclick = () => {
      runAiDiagnose({
        rule_id: rec.rule_id,
        rule_name: rec.rule_name,
        severity: rec.severity,
        target_type: rec.target_type,
        target_name: rec.target_name,
        env: rec.env,
        trigger_time: rec.trigger_time || Math.floor(Date.now() / 1000),
        trigger_value: rec.trigger_value,
        force_refresh: true,
      });
    };
  }

  function renderAiDiagForm(ctx) {
    const c = ctx || {};
    const body = document.getElementById("aidBody");
    const footActions = document.getElementById("aidFootActions");
    document.getElementById("aidTitle").textContent = "发起 AI 多维根因诊断";
    body.innerHTML = `
      <div class="oad-msg" id="aidFormMsg"></div>
      <div class="aid-sec">
        <h4>输入待诊断对象与告警上下文</h4>
        <div class="oad-row2">
          <div class="oad-field">
            <label for="aidTargetType">对象类型</label>
            <select id="aidTargetType">
              <option value="service" ${c.target_type === "host" ? "" : "selected"}>业务服务 (Service)</option>
              <option value="host" ${c.target_type === "host" ? "selected" : ""}>服务器主机 (Host)</option>
            </select>
          </div>
          <div class="oad-field">
            <label for="aidTargetName">服务名 / 主机名 *</label>
            <input id="aidTargetName" type="text" value="${escHtml(c.target_name || c.service_name || c.host || "")}" placeholder="例如 order-service" />
          </div>
        </div>
        <div class="oad-row2">
          <div class="oad-field">
            <label for="aidEnv">运行环境（可选）</label>
            <input id="aidEnv" type="text" value="${escHtml(c.env || "")}" placeholder="如 test / prod" />
          </div>
          <div class="oad-field">
            <label for="aidRuleName">告警规则 / 现象描述</label>
            <input id="aidRuleName" type="text" value="${escHtml(c.rule_name || "")}" placeholder="例如 接口 5xx 错误率过高" />
          </div>
        </div>
        <div class="oad-field" style="margin-bottom:0;">
          <label style="display:flex;align-items:center;gap:7px;cursor:pointer;font-weight:500;">
            <input id="aidForceChk" type="checkbox" style="width:15px;height:15px;margin:0;" />
            <span>跳过 5 分钟防抖缓存，强制拉取最新 [T-3m, T+1m] 指标/日志/链路重新分析</span>
          </label>
        </div>
      </div>
    `;
    footActions.innerHTML = '<button type="button" class="oad-btn oad-btn-primary" id="aidRunFormBtn">开始多维根因诊断</button>';
    document.getElementById("aidRunFormBtn").onclick = () => {
      const targetName = document.getElementById("aidTargetName").value.trim();
      const msgEl = document.getElementById("aidFormMsg");
      if (!targetName) {
        msgEl.className = "oad-msg is-err";
        msgEl.textContent = "请先填写待诊断的服务名或主机名";
        return;
      }
      runAiDiagnose({
        target_type: document.getElementById("aidTargetType").value,
        target_name: targetName,
        env: document.getElementById("aidEnv").value.trim(),
        rule_name: document.getElementById("aidRuleName").value.trim() || (targetName + " 实时根因诊断"),
        trigger_time: Math.floor(Date.now() / 1000),
        force_refresh: document.getElementById("aidForceChk").checked,
      });
    };
  }

  function runAiDiagnose(payload) {
    aiDiagState.lastRequest = payload;
    const body = document.getElementById("aidBody");
    const footActions = document.getElementById("aidFootActions");
    body.innerHTML = '<div class="aid-sec"><div style="font-weight:600;margin-bottom:6px;">正在并行聚合多维观测信号…</div><div style="font-size:12px;opacity:0.78;">1) 拉取 VictoriaMetrics 黄金指标波动<br/>2) 去重检索同时段 Top ERROR 日志并执行本地敏感脱敏<br/>3) 检索 Jaeger 异常 / 慢调用链 Span<br/>4) 调用 /obshub-ai 大模型（12 秒硬超时保护，未配置时自动降级三态证据卡）</div></div>';
    footActions.innerHTML = "";
    obshubApi("/rd/ai/diagnose", { method: "POST", body: JSON.stringify(payload) }).then(({ ok, data }) => {
      if (!ok || !data || data.error) {
        body.innerHTML = '<div class="oad-msg is-err" style="display:block;">诊断失败：' + escHtml((data && data.error) || "请求异常") + "</div>";
        return;
      }
      renderAiDiagRecord(data);
      checkAiDiagBar(true);
    });
  }

  window.ObsHubAiDiagDrawer = {
    openById(id) {
      const mask = ensureAiDiagDrawer();
      mask.classList.add("is-open");
      const body = document.getElementById("aidBody");
      body.innerHTML = '<div class="aid-sec">正在加载 AI 诊断记录 #' + escHtml(String(id)) + "…</div>";
      obshubApi("/rd/ai/diagnoses/" + encodeURIComponent(String(id))).then(({ ok, data }) => {
        if (!ok || !data || data.error) {
          body.innerHTML = '<div class="oad-msg is-err" style="display:block;">加载诊断记录失败：' + escHtml((data && data.error) || "未找到记录") + "</div>";
          return;
        }
        renderAiDiagRecord(data);
      });
    },
    openDiagnose(ctx) {
      const mask = ensureAiDiagDrawer();
      mask.classList.add("is-open");
      const c = ctx || {};
      if (c.id) {
        this.openById(c.id);
        return;
      }
      if (c.auto_run && (c.target_name || c.service_name || c.host)) {
        runAiDiagnose(c);
        return;
      }
      renderAiDiagForm(c);
    },
    openList() {
      const mask = ensureAiDiagDrawer();
      mask.classList.add("is-open");
      document.getElementById("aidTitle").textContent = "AI 告警诊断历史记录";
      const body = document.getElementById("aidBody");
      const footActions = document.getElementById("aidFootActions");
      body.innerHTML = '<div class="aid-sec">正在加载近期诊断记录…</div>';
      footActions.innerHTML = '<button type="button" class="oad-btn oad-btn-primary" id="aidListNewBtn">发起实时诊断</button>';
      document.getElementById("aidListNewBtn").onclick = () => renderAiDiagForm({});
      obshubApi("/rd/ai/diagnoses?limit=25").then(({ ok, data }) => {
        const items = (ok && data && data.items) || [];
        if (!items.length) {
          body.innerHTML = '<div class="aid-sec"><div style="font-weight:600;margin-bottom:4px;">暂无 AI 诊断记录</div><div style="font-size:12px;opacity:0.75;">当告警规则触发回调（/rd/ai/alert-webhook）或点击右上角「发起诊断」后，多维根因分析与三态证据卡会沉淀在此处。</div></div>';
          return;
        }
        body.innerHTML = items.map((it) => `
          <div class="aid-list-item" data-diag-id="${it.id}">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px;">
              <strong style="font-size:12.5px;">${escHtml(it.rule_name || it.target_name)}</strong>
              <span class="oadb-pill ${it.llm_used ? "is-ok" : "is-deg"}">${it.llm_used ? "LLM" : "证据降级"}</span>
            </div>
            <div style="font-size:12px;opacity:0.86;line-height:1.45;margin-bottom:4px;">${escHtml(String(it.summary || "").slice(0, 140))}</div>
            <div style="font-size:11px;opacity:0.68;display:flex;gap:10px;flex-wrap:wrap;">
              <span>对象：${escHtml(it.target_name || "-")}</span>
              <span>时间：${escHtml(fmtEpoch(it.created_at))}</span>
              <span>脱敏 ${it.redaction_count || 0} 处 · ${it.latency_ms || 0}ms</span>
            </div>
          </div>
        `).join("");
        body.querySelectorAll("[data-diag-id]").forEach((el) => {
          el.onclick = () => window.ObsHubAiDiagDrawer.openById(el.getAttribute("data-diag-id"));
        });
      });
    },
    close() {
      const mask = document.getElementById("obshub-ai-diag-mask");
      if (mask) mask.classList.remove("is-open");
    },
  };

  function hideAiDiagBar() {
    const el = document.getElementById("obshub-ai-diag-bar");
    if (el) el.style.display = "none";
  }

  function checkAiDiagBar(force) {
    if (activeHref) { hideAiDiagBar(); return; }
    if (!ALERT_ROUTES_RE.test(window.location.pathname || "")) { hideAiDiagBar(); return; }
    if (!localStorage.getItem("access_token")) return;
    if (aiDiagState.fetchingBar && !force) return;
    aiDiagState.fetchingBar = true;
    Promise.all([
      obshubApi("/rd/ai/status"),
      obshubApi("/rd/ai/diagnoses?limit=4"),
    ]).then(([stRes, listRes]) => {
      aiDiagState.fetchingBar = false;
      if (activeHref || !ALERT_ROUTES_RE.test(window.location.pathname || "")) { hideAiDiagBar(); return; }
      const content = document.querySelector("#root > div > div.content");
      if (!content) return;
      ensureStyles();
      let bar = document.getElementById("obshub-ai-diag-bar");
      if (!bar) {
        bar = document.createElement("div");
        bar.id = "obshub-ai-diag-bar";
        const steward = document.getElementById("obshub-steward-banner");
        if (steward && steward.parentNode === content) {
          steward.insertAdjacentElement("afterend", bar);
        } else {
          content.insertBefore(bar, content.firstChild);
        }
      }
      const st = (stRes.ok && stRes.data) || {};
      const items = (listRes.ok && listRes.data && listRes.data.items) || [];
      const modePill = st.llm_configured
        ? '<span class="oadb-pill is-ok">AI 模型就绪 · ' + escHtml(st.llm_model || st.llm_provider || "LLM") + "</span>"
        : '<span class="oadb-pill is-deg">三态证据降级模式（未配置 /obshub-ai 模型）</span>';

      bar.innerHTML = `
        <div class="oadb-row">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <strong style="display:inline-flex;align-items:center;gap:5px;">${AI_ICON_SVG}<span>AI 告警根因诊断</span></strong>
            ${modePill}
            <span style="font-size:11.5px;opacity:0.72;">5m 防抖 · 12s 硬超时 · 出站强制脱敏</span>
          </div>
          <div style="display:flex;gap:7px;align-items:center;">
            <button type="button" class="oad-btn oad-btn-primary" id="oadbTriggerBtn" style="height:27px;padding:0 11px;font-size:12px;">发起实时诊断</button>
            <button type="button" class="oad-btn" id="oadbHistoryBtn" style="height:27px;padding:0 10px;font-size:12px;">诊断记录 (${st.persisted_total || items.length})</button>
            <button type="button" class="oad-btn" id="oadbHealCenterBtn" style="height:27px;padding:0 10px;font-size:12px;">自愈战报与审批</button>
          </div>
        </div>
        ${items.length ? '<div class="oadb-chips">' + items.map((it) => `
          <button type="button" class="oadb-chip" data-diag-id="${it.id}" title="${escHtml(it.summary || "")}">
            <span class="oadb-pill ${it.llm_used ? "is-ok" : "is-deg"}">${it.llm_used ? "AI" : "证据"}</span>
            <span class="oadb-chip-txt">${escHtml(it.target_name || it.rule_name)} · ${escHtml(String(it.summary || "").slice(0, 36))}</span>
          </button>
        `).join("") + "</div>" : ""}
      `;
      bar.style.display = "block";
      document.getElementById("oadbTriggerBtn").onclick = () => window.ObsHubAiDiagDrawer.openDiagnose({});
      document.getElementById("oadbHistoryBtn").onclick = () => window.ObsHubAiDiagDrawer.openList();
      document.getElementById("oadbHealCenterBtn").onclick = () => showEmbedded("/view/self-healing");
      bar.querySelectorAll("[data-diag-id]").forEach((btn) => {
        btn.onclick = () => window.ObsHubAiDiagDrawer.openById(btn.getAttribute("data-diag-id"));
      });
    }).catch(() => { aiDiagState.fetchingBar = false; });
  }

  // Trigger smart steward & AI diagnosis bar on alert routes & SPA transitions
  const origHide = hideEmbedded;
  hideEmbedded = function () {
    origHide.apply(this, arguments);
    setTimeout(() => { checkAlertSteward(false); checkAiDiagBar(false); }, 180);
  };
  const origShow = showEmbedded;
  showEmbedded = function () {
    hideStewardBanner();
    hideAiDiagBar();
    origShow.apply(this, arguments);
  };
  window.addEventListener("popstate", () => setTimeout(() => { checkAlertSteward(false); checkAiDiagBar(false); }, 220));
  setTimeout(() => { checkAlertSteward(false); checkAiDiagBar(false); }, 800);

  /* ========================================================================
   * Global Real-Time Alert Center: Sidebar「告警通知」Badge + Transient Top-Right Notice — v0.4.4
   * - 移除右上角常驻悬浮胶囊，彻底避免遮挡各业务页面右上角按钮
   * - 在左侧导航栏「告警通知」菜单项右侧挂载紧凑徽标，随时点击打开实时告警中心
   * - 右上角浮窗仅在「每次刷新/重新登录」或「出现全新严重故障」时展示，默认 10s 自动收起（悬停暂停）
   * ======================================================================== */
  const ALERT_ACK_KEY = "obshub_alert_ack_v1";
  const ALERT_ENV_KEY = "obshub_alert_watch_env_v1";
  const ALERT_POPUP_MODE_KEY = "obshub_alert_popup_mode_v1";
  const TRANSIENT_ALERT_MS = 10000;
  const alertCornerState = {
    items: [],
    counts: { crit: 0, warn: 0, total: 0 },
    sslUrgent3d: { count: 0, domains: [] },
    popoverOpen: false,
    pollTimer: null,
    pollIntervalMs: 25000,
    inFlight: false,
    initialNoticeShown: false,
    seenCritFps: new Set(),
    transientItems: [],
    transientSummary: "",
    autoHideTimer: null,
    hoverPaused: false,
  };

  function getAlertPopupMode() {
    try { return localStorage.getItem(ALERT_POPUP_MODE_KEY) || "smart"; } catch (_) { return "smart"; }
  }

  function setAlertPopupMode(mode) {
    try { localStorage.setItem(ALERT_POPUP_MODE_KEY, mode === "silent" ? "silent" : "smart"); } catch (_) {}
  }

  function loadAlertAckMap() {
    try {
      const raw = JSON.parse(localStorage.getItem(ALERT_ACK_KEY) || "{}");
      return raw && typeof raw === "object" ? raw : {};
    } catch (_) { return {}; }
  }

  function saveAlertAckMap(map) {
    try { localStorage.setItem(ALERT_ACK_KEY, JSON.stringify(map)); } catch (_) {}
  }

  function getWatchEnv() {
    try { return localStorage.getItem(ALERT_ENV_KEY) || "prod"; } catch (_) { return "prod"; }
  }

  function setWatchEnv(env) {
    try { localStorage.setItem(ALERT_ENV_KEY, env || "prod"); } catch (_) {}
  }

  function isItemSuppressed(fp, ackMap) {
    const rec = ackMap[fp];
    if (!rec) return false;
    if (rec.mode === "dismiss") return true;
    if (rec.snoozeUntil && Number(rec.snoozeUntil) > Date.now()) return true;
    return false;
  }

  function reconcileAckMap(activeItems) {
    const ackMap = loadAlertAckMap();
    const activeSet = new Set((activeItems || []).map((i) => i.fingerprint));
    let dirty = false;
    const now = Date.now();
    Object.keys(ackMap).forEach((fp) => {
      const rec = ackMap[fp];
      if (!rec) { delete ackMap[fp]; dirty = true; return; }
      if (rec.mode === "dismiss" && !activeSet.has(fp)) {
        delete ackMap[fp];
        dirty = true;
      } else if (rec.snoozeUntil && Number(rec.snoozeUntil) <= now) {
        delete ackMap[fp];
        dirty = true;
      }
    });
    if (dirty) saveAlertAckMap(ackMap);
    return ackMap;
  }

  function clearTransientAlertNotice() {
    if (alertCornerState.autoHideTimer) {
      clearTimeout(alertCornerState.autoHideTimer);
      alertCornerState.autoHideTimer = null;
    }
    alertCornerState.transientItems = [];
    alertCornerState.transientSummary = "";
    const stack = document.getElementById("obshub-alert-stack");
    if (stack) stack.innerHTML = "";
  }

  function scheduleTransientAutoHide(ms) {
    if (alertCornerState.autoHideTimer) clearTimeout(alertCornerState.autoHideTimer);
    if (alertCornerState.hoverPaused) return;
    alertCornerState.autoHideTimer = setTimeout(() => {
      alertCornerState.autoHideTimer = null;
      clearTransientAlertNotice();
    }, ms || TRANSIENT_ALERT_MS);
  }

  function ensureAlertCorner() {
    ensureStyles();
    let wrap = document.getElementById("obshub-alert-corner");
    if (!wrap) {
      wrap = document.createElement("div");
      wrap.id = "obshub-alert-corner";
      wrap.innerHTML = '<div id="obshub-alert-stack"></div>';
      document.body.appendChild(wrap);
      wrap.addEventListener("mouseenter", () => {
        alertCornerState.hoverPaused = true;
        if (alertCornerState.autoHideTimer) {
          clearTimeout(alertCornerState.autoHideTimer);
          alertCornerState.autoHideTimer = null;
        }
      });
      wrap.addEventListener("mouseleave", () => {
        alertCornerState.hoverPaused = false;
        if (alertCornerState.transientItems.length || alertCornerState.transientSummary) {
          scheduleTransientAutoHide(3500);
        }
      });
    }
    let pop = document.getElementById("obshub-alert-popover");
    if (!pop) {
      pop = document.createElement("div");
      pop.id = "obshub-alert-popover";
      document.body.appendChild(pop);
    }
    return wrap;
  }

  function findAlertMenuRow() {
    const viewport = document.querySelector("[data-radix-scroll-area-viewport]") || document.querySelector("aside");
    if (!viewport) return null;
    const spans = Array.from(viewport.querySelectorAll("span"));
    for (const sp of spans) {
      if (sp.children.length > 0) continue;
      const t = (sp.textContent || "").trim();
      if (t === "告警通知" || t === "Alerting" || t === "告警通知") {
        const row = sp.closest("div.group") || (sp.parentElement && sp.parentElement.parentElement);
        if (row) return row;
      }
    }
    return null;
  }

  function mountSidebarAlertBadge() {
    const row = findAlertMenuRow();
    if (!row) return null;
    let badge = document.getElementById("obshub-sidebar-alert-badge");
    if (!badge || !row.contains(badge)) {
      if (badge) badge.remove();
      badge = document.createElement("button");
      badge.type = "button";
      badge.id = "obshub-sidebar-alert-badge";
      const chev = row.querySelector(":scope > span.anticon");
      if (chev) row.insertBefore(badge, chev);
      else row.appendChild(badge);
      badge.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        alertCornerState.popoverOpen = !alertCornerState.popoverOpen;
        if (alertCornerState.popoverOpen) clearTransientAlertNotice();
        renderAlertCorner();
      });
    }
    return badge;
  }

  function mountSidebarSslBadge() {
    const grp = document.querySelector('.obshub-group[data-obshub-group="obshub-ssl"]');
    const row = grp && grp.firstElementChild;
    if (!row) return null;
    let badge = document.getElementById("obshub-sidebar-ssl-badge");
    if (!badge || !row.contains(badge)) {
      if (badge) badge.remove();
      badge = document.createElement("button");
      badge.type = "button";
      badge.id = "obshub-sidebar-ssl-badge";
      const chev = row.querySelector(":scope > span.obshub-chev");
      if (chev) row.insertBefore(badge, chev);
      else row.appendChild(badge);
      badge.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        showEmbedded("/ssl-console");
      });
    }
    return badge;
  }

  function renderSidebarSslBadge() {
    const ssl = alertCornerState.sslUrgent3d || { count: 0, domains: [] };
    const cnt = Number(ssl.count || 0);
    const badge = mountSidebarSslBadge();
    if (badge) {
      if (cnt <= 0) {
        badge.style.display = "none";
      } else {
        badge.style.display = "inline-flex";
        badge.textContent = String(cnt);
        const domPreview = (ssl.domains || []).slice(0, 5).join("、");
        badge.title = `有 ${cnt} 张 SSL 证书剩余不足 3 天（含已过期），点击前往处理` + (domPreview ? `：${domPreview}` : "");
      }
    }
    const subLink = document.querySelector('.obshub-subitem[data-href="/ssl-console"]');
    if (subLink) {
      let subBadge = subLink.querySelector(".obshub-ssl-sub-badge");
      if (cnt > 0) {
        if (!subBadge) {
          subBadge = document.createElement("span");
          subBadge.className = "obshub-ssl-sub-badge";
          subBadge.style.cssText = "display:inline-flex;align-items:center;justify-content:center;min-width:17px;height:16px;padding:0 5px;border-radius:999px;background:#ef4444;color:#fff;font-size:10.5px;font-weight:700;line-height:1;flex-shrink:0;";
          subLink.appendChild(subBadge);
        }
        subBadge.textContent = String(cnt);
      } else if (subBadge) {
        subBadge.remove();
      }
    }
  }

  document.addEventListener("click", (e) => {
    if (!alertCornerState.popoverOpen) return;
    const pop = document.getElementById("obshub-alert-popover");
    const badge = document.getElementById("obshub-sidebar-alert-badge");
    if (pop && pop.contains(e.target)) return;
    if (badge && badge.contains(e.target)) return;
    alertCornerState.popoverOpen = false;
    renderAlertCorner();
  });

  function renderSidebarDomainBadges() {
    // v0.4.21: 在左侧「监控驾驶舱」子项（基础设施 / 业务监控 / 中间件监控）右侧挂载归属域告警徽标
    const dc = alertCornerState.domainCounts || {};
    const mapping = [
      { key: "infra", href: "/view/cockpit?tab=infra", label: "基础设施" },
      { key: "business", href: "/view/cockpit?tab=business", label: "业务监控" },
      { key: "middleware", href: "/view/cockpit?tab=middleware", label: "中间件监控" },
    ];
    for (const m of mapping) {
      const link = document.querySelector(`.obshub-subitem[data-href="${m.href}"]`);
      if (!link) continue;
      const stat = dc[m.key] || { total: 0, crit: 0, warn: 0 };
      const total = Number(stat.total || 0);
      const crit = Number(stat.crit || 0);
      let badge = link.querySelector(".obshub-domain-sub-badge");
      if (total > 0) {
        link.style.display = "flex";
        link.style.alignItems = "center";
        link.style.justifyContent = "space-between";
        if (!badge) {
          badge = document.createElement("span");
          badge.className = "obshub-domain-sub-badge";
          badge.style.cssText = "display:inline-flex;align-items:center;justify-content:center;min-width:17px;height:16px;padding:0 5px;border-radius:999px;color:#fff;font-size:10.5px;font-weight:700;line-height:1;flex-shrink:0;margin-left:6px;";
          link.appendChild(badge);
        }
        badge.style.background = crit > 0 ? "#ef4444" : "#f59e0b";
        badge.textContent = String(total);
        badge.title = `${m.label}有 ${total} 条活跃告警` + (crit > 0 ? `（含 ${crit} 条严重）` : "");
      } else if (badge) {
        badge.remove();
      }
    }
  }

  function focusCockpitForAlert(item) {
    const tab = item.action_tab || "business";
    const href = "/view/cockpit?tab=" + encodeURIComponent(tab);
    showEmbedded(href);
    const sendFocus = () => {
      const f = document.getElementById("obshub-iframe-cockpit");
      if (f && f.contentWindow) {
        try {
          f.contentWindow.postMessage({
            type: "obshub-cockpit-focus",
            payload: { tab, filter: item.action_filter || "", host: item.host || "", env: item.env || "" },
          }, window.location.origin);
        } catch (_) {}
      }
    };
    setTimeout(sendFocus, 120);
    setTimeout(sendFocus, 650);
    setTimeout(sendFocus, 1400);
  }

  function handleAlertCardAction(act, item) {
    if (!item) return;
    if (act === "investigate") {
      alertCornerState.popoverOpen = false;
      clearTransientAlertNotice();
      focusCockpitForAlert(item);
      renderAlertCorner();
    } else if (act === "diagnose") {
      alertCornerState.popoverOpen = false;
      clearTransientAlertNotice();
      if (window.ObsHubAiDiagDrawer) {
        window.ObsHubAiDiagDrawer.openDiagnose({
          target_type: item.service ? "service" : "host",
          target_name: item.service || item.host || "",
          env: item.env || "",
          rule_name: item.title || "",
          auto_run: Boolean(item.service || item.host),
        });
      }
      renderAlertCorner();
    } else if (act === "wizard") {
      alertCornerState.popoverOpen = false;
      clearTransientAlertNotice();
      if (window.ObsHubAlertDrawer) {
        window.ObsHubAlertDrawer.open({
          intent: item.kind === "process_down" ? "process_down" : (item.service ? "trace_error_rate" : "host_resource_high"),
          target_name: item.service || item.host || "",
          host: item.host || "",
          env: item.env || "",
        });
      }
      renderAlertCorner();
    } else if (act === "snooze") {
      const m = loadAlertAckMap();
      m[item.fingerprint] = { mode: "snooze", snoozeUntil: Date.now() + 30 * 60 * 1000 };
      saveAlertAckMap(m);
      alertCornerState.transientItems = alertCornerState.transientItems.filter((x) => x.fingerprint !== item.fingerprint);
      renderAlertCorner();
    } else if (act === "dismiss") {
      const m = loadAlertAckMap();
      m[item.fingerprint] = { mode: "dismiss" };
      saveAlertAckMap(m);
      alertCornerState.transientItems = alertCornerState.transientItems.filter((x) => x.fingerprint !== item.fingerprint);
      renderAlertCorner();
    }
  }

  function renderAlertCorner() {
    if (!localStorage.getItem("access_token")) return;
    ensureAlertCorner();
    const stack = document.getElementById("obshub-alert-stack");
    const pop = document.getElementById("obshub-alert-popover");
    const badge = mountSidebarAlertBadge();
    renderSidebarSslBadge();
    renderSidebarDomainBadges();
    const items = alertCornerState.items || [];
    const ackMap = reconcileAckMap(items);
    const critItems = items.filter((i) => i.level === "crit");
    const warnItems = items.filter((i) => i.level !== "crit");

    // 1. Update compact badge next to「告警通知」in the left sidebar (zero overlap with main page!)
    if (badge) {
      if (!items.length) {
        badge.style.display = "none";
      } else {
        badge.style.display = "inline-flex";
        badge.classList.toggle("is-warn-only", critItems.length === 0);
        badge.textContent = String(items.length);
        badge.title =
          (critItems.length ? `严重 ${critItems.length}` : "") +
          (critItems.length && warnItems.length ? " · " : "") +
          (warnItems.length ? `关注 ${warnItems.length}` : "") +
          "（点击打开实时告警中心）";
      }
    }

    // 2. Render side-anchored Alert Center Popover when user clicks sidebar badge
    if (alertCornerState.popoverOpen) {
      const watchEnv = getWatchEnv();
      const popupMode = getAlertPopupMode();
      // Align popover nicely next to the sidebar without touching top-right buttons
      const sidebarAside = document.querySelector("#root aside, aside");
      const sideW = sidebarAside ? Math.round(sidebarAside.getBoundingClientRect().width) : 172;
      pop.style.left = Math.max(64, sideW + 8) + "px";
      pop.classList.add("is-open");
      pop.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
          <strong style="font-size:13px;">实时告警中心 (${items.length})</strong>
          <button type="button" class="oac-x" id="oacPopClose">✕</button>
        </div>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:10px;padding-bottom:8px;border-bottom:1px solid rgba(128,128,148,0.2);">
          <select id="oacEnvSel" style="height:24px;font-size:11.5px;border-radius:6px;border:1px solid #d5d8e0;padding:0 6px;background:transparent;color:inherit;">
            <option value="prod" ${watchEnv === "prod" ? "selected" : ""}>仅监控 prod</option>
            <option value="all" ${watchEnv === "all" ? "selected" : ""}>监控全部环境</option>
          </select>
          <select id="oacModeSel" style="height:24px;font-size:11.5px;border-radius:6px;border:1px solid #d5d8e0;padding:0 6px;background:transparent;color:inherit;">
            <option value="smart" ${popupMode === "smart" ? "selected" : ""}>刷新/新增严重时弹 10s</option>
            <option value="silent" ${popupMode === "silent" ? "selected" : ""}>静默模式（仅侧栏红点）</option>
          </select>
          <button type="button" class="oac-btn" id="oacResetAckBtn" style="height:24px;margin-left:auto;">重置静默</button>
        </div>
        ${items.length ? items.map((it, idx) => `
          <div class="oac-pop-item" data-pidx="${idx}">
            <div style="display:flex;align-items:center;gap:6px;margin-bottom:4px;flex-wrap:wrap;">
              <span class="oac-badge ${it.level === "crit" ? "" : "warn"}">${it.level === "crit" ? "严重" : "关注"}</span>
              ${it.domain_label ? `<span style="display:inline-flex;align-items:center;padding:1px 6px;border-radius:4px;font-size:10.5px;font-weight:600;background:rgba(99,102,241,0.12);color:#4f46e5;">${escHtml(it.domain_label)}${it.action_filter ? " · " + escHtml(it.action_filter) : ""}</span>` : ""}
              <strong style="font-size:12.5px;">${escHtml(it.title)}</strong>
            </div>
            <div class="oac-detail" style="margin-bottom:6px;">${escHtml(it.detail)}</div>
            <div class="oac-actions">
              <button type="button" class="oac-btn primary" data-act="investigate">立即排查</button>
              <button type="button" class="oac-btn" data-act="diagnose">AI 诊断</button>
              ${it.kind === "process_down" ? '<button type="button" class="oac-btn" data-act="wizard">补配告警</button>' : ""}
            </div>
          </div>
        `).join("") : '<div style="text-align:center;color:#94a3b8;padding:18px 8px;font-size:12.5px;">当前监控范围内无活跃告警</div>'}
      `;
      document.getElementById("oacPopClose").onclick = () => { alertCornerState.popoverOpen = false; renderAlertCorner(); };
      document.getElementById("oacEnvSel").onchange = (ev) => { setWatchEnv(ev.target.value); pollLiveAlerts(true); };
      document.getElementById("oacModeSel").onchange = (ev) => {
        setAlertPopupMode(ev.target.value);
        if (ev.target.value === "silent") clearTransientAlertNotice();
      };
      document.getElementById("oacResetAckBtn").onclick = () => { saveAlertAckMap({}); renderAlertCorner(); };
      pop.querySelectorAll(".oac-pop-item").forEach((el) => {
        const it = items[Number(el.dataset.pidx)];
        el.querySelectorAll("button[data-act]").forEach((b) => {
          b.onclick = () => handleAlertCardAction(b.dataset.act, it);
        });
      });
    } else {
      pop.classList.remove("is-open");
    }

    // 3. Render transient top-right cards ONLY when triggered (refresh/login or brand-new crit), auto-hides in 10s
    if (alertCornerState.popoverOpen || getAlertPopupMode() === "silent") {
      stack.innerHTML = "";
      return;
    }

    const activeTransient = (alertCornerState.transientItems || []).filter((i) => !isItemSuppressed(i.fingerprint, ackMap));
    if (activeTransient.length) {
      const shown = activeTransient.slice(0, 2);
      const overflow = activeTransient.length - shown.length;
      stack.innerHTML = shown.map((it, idx) => `
        <div class="oac-card" data-cidx="${idx}">
          <div class="oac-card-head">
            <div class="oac-card-title">
              <span class="oac-badge">严重</span>
              <span>${escHtml(it.title)}</span>
            </div>
            <button type="button" class="oac-x" data-act="close-transient" title="收起提示（可随时在左侧「告警通知」右侧徽标查看）">✕</button>
          </div>
          <div class="oac-detail">${escHtml(it.detail)}</div>
          <div class="oac-actions">
            <button type="button" class="oac-btn primary" data-act="investigate">立即排查</button>
            <button type="button" class="oac-btn" data-act="diagnose">AI 诊断</button>
            <button type="button" class="oac-btn" data-act="wizard">补配告警</button>
            <button type="button" class="oac-btn" data-act="snooze" style="margin-left:auto;">静默 30m</button>
          </div>
          <div style="font-size:11px;color:#94a3b8;margin-top:6px;">10 秒后自动收起至左侧「告警通知」徽标（悬停暂停）</div>
        </div>
      `).join("") + (overflow > 0
        ? `<button type="button" class="oac-btn" id="oacMoreBtn" style="align-self:flex-end;">+${overflow} 条严重告警，点击查看全部</button>`
        : "");
      stack.querySelectorAll(".oac-card").forEach((card) => {
        const it = shown[Number(card.dataset.cidx)];
        card.querySelectorAll("button[data-act]").forEach((b) => {
          b.onclick = () => {
            if (b.dataset.act === "close-transient") {
              clearTransientAlertNotice();
              return;
            }
            handleAlertCardAction(b.dataset.act, it);
          };
        });
      });
      const moreBtn = document.getElementById("oacMoreBtn");
      if (moreBtn) moreBtn.onclick = () => { clearTransientAlertNotice(); alertCornerState.popoverOpen = true; renderAlertCorner(); };
      return;
    }

    if (alertCornerState.transientSummary) {
      stack.innerHTML = `
        <div class="oac-card is-summary">
          <div class="oac-card-head">
            <div class="oac-card-title">
              <span class="oac-badge warn">告警概览</span>
              <span>${escHtml(alertCornerState.transientSummary)}</span>
            </div>
            <button type="button" class="oac-x" id="oacSummaryClose">✕</button>
          </div>
          <div class="oac-actions">
            <button type="button" class="oac-btn" id="oacSummaryOpen">打开实时告警中心</button>
            <span style="font-size:11px;color:#94a3b8;margin-left:auto;">即将自动收起至「告警通知」</span>
          </div>
        </div>
      `;
      const cBtn = document.getElementById("oacSummaryClose");
      if (cBtn) cBtn.onclick = () => clearTransientAlertNotice();
      const oBtn = document.getElementById("oacSummaryOpen");
      if (oBtn) oBtn.onclick = () => { clearTransientAlertNotice(); alertCornerState.popoverOpen = true; renderAlertCorner(); };
      return;
    }

    stack.innerHTML = "";
  }

  function pollLiveAlerts(force) {
    if (document.hidden || alertCornerState.inFlight) return;
    if (!localStorage.getItem("access_token")) return;
    if (userProfileState.isRdScoped) return;
    alertCornerState.inFlight = true;
    const env = getWatchEnv();
    obshubApi("/rd/cockpit/alerts-live?env=" + encodeURIComponent(env) + (force ? "&refresh=1" : "")).then(({ ok, data }) => {
      alertCornerState.inFlight = false;
      if (!ok || !data || !Array.isArray(data.items)) {
        scheduleNextAlertPoll(60000);
        return;
      }
      const items = data.items;
      alertCornerState.items = items;
      alertCornerState.counts = data.counts || { crit: 0, warn: 0, total: items.length };
      alertCornerState.domainCounts = data.domain_counts || {};
      alertCornerState.sslUrgent3d = data.ssl_urgent_3d || { count: 0, domains: [] };

      const ackMap = reconcileAckMap(items);
      const critItems = items.filter((i) => i.level === "crit");
      const warnItems = items.filter((i) => i.level !== "crit");
      const unsuppressedCrits = critItems.filter((i) => !isItemSuppressed(i.fingerprint, ackMap));
      const mode = getAlertPopupMode();

      if (!alertCornerState.initialNoticeShown) {
        // Trigger once per page refresh / fresh login, then auto-hide in 10s
        alertCornerState.initialNoticeShown = true;
        critItems.forEach((i) => alertCornerState.seenCritFps.add(i.fingerprint));
        if (mode !== "silent" && items.length > 0) {
          if (unsuppressedCrits.length > 0) {
            alertCornerState.transientItems = unsuppressedCrits;
            alertCornerState.transientSummary = "";
            scheduleTransientAutoHide(TRANSIENT_ALERT_MS);
          } else {
            alertCornerState.transientItems = [];
            alertCornerState.transientSummary =
              `当前共有 ${items.length} 条告警` +
              (critItems.length ? `（严重 ${critItems.length}` + (warnItems.length ? ` · 关注 ${warnItems.length}）` : "）") : `（关注 ${warnItems.length}）`);
            scheduleTransientAutoHide(8000);
          }
        }
      } else {
        // Only pop up again while staying on page if a BRAND-NEW critical alert appears
        const brandNewCrits = unsuppressedCrits.filter((i) => !alertCornerState.seenCritFps.has(i.fingerprint));
        critItems.forEach((i) => alertCornerState.seenCritFps.add(i.fingerprint));
        if (mode !== "silent" && brandNewCrits.length > 0) {
          alertCornerState.transientItems = brandNewCrits;
          alertCornerState.transientSummary = "";
          scheduleTransientAutoHide(TRANSIENT_ALERT_MS);
        }
      }

      renderAlertCorner();
      scheduleNextAlertPoll(25000);
    }).catch(() => {
      alertCornerState.inFlight = false;
      scheduleNextAlertPoll(60000);
    });
  }

  function scheduleNextAlertPoll(ms) {
    if (alertCornerState.pollTimer) clearTimeout(alertCornerState.pollTimer);
    if (document.hidden) return;
    alertCornerState.pollIntervalMs = ms || 25000;
    alertCornerState.pollTimer = setTimeout(() => pollLiveAlerts(false), alertCornerState.pollIntervalMs);
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      if (alertCornerState.pollTimer) { clearTimeout(alertCornerState.pollTimer); alertCornerState.pollTimer = null; }
    } else {
      pollLiveAlerts(false);
    }
  });
  setTimeout(() => pollLiveAlerts(false), 1800);

  /* ========================================================================
   * v0.4.2: AI Sidebar Collapse Overlap Fix + AI Session Archive & Delete
   * - OpenSpec: ai-sidebar-collapse-layout-fix & ai-session-archive-and-delete
   * - 1) 路由隔离同步 body.obshub-ai-route 与旧内核兜底类 .obshub-ai-sidebar-collapsed
   * - 2) 拦截 GET /api/n9e/assistant/chat/history，默认活跃区保留最新 30 条，超额自动归档
   * - 3) 活跃会话「...」菜单追加「归档会话」；侧栏底部挂载「已归档会话 (N)」管理抽屉
   * - 4) 归档区内彻底删除强制二次确认，调用原生 DELETE /api/n9e/assistant/chat/:chatId + 审计清理
   * ======================================================================== */
  const aiArchiveState = {
    limit: 30,
    allChats: [],
    activeList: [],
    archivedList: [],
    archivedMeta: new Map(),
    exemptIds: new Set(),
    hiddenChatIds: new Set(),
    drawerOpen: false,
    searchQuery: "",
    pendingMenuChat: null,
    bootstrapped: false,
    syncLayoutTimer: null,
  };

  function isAiRoute() {
    return /^\/obshub-ai(\/|$)/.test(window.location.pathname || "");
  }

  function currentAiChatIdFromUrl() {
    const m = (window.location.pathname || "").match(/^\/obshub-ai\/chat\/([^/?#]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  function formatArchiveTime(ts) {
    const n = Number(ts || 0);
    if (!n) return "-";
    const d = new Date(n > 1e12 ? n : n * 1000);
    if (Number.isNaN(d.getTime())) return "-";
    const pad = (v) => String(v).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function findAiSidebarEl() {
    if (!isAiRoute()) return null;
    const asides = Array.from(document.querySelectorAll("aside"));
    for (const a of asides) {
      if (a.querySelector('input[placeholder*="搜索会话"], input[placeholder*="Search conversations"], button[aria-label="收起 AI 侧栏"], button[aria-label="Collapse AI sidebar"]')) {
        return a;
      }
    }
    return null;
  }

  function syncAiRouteLayout() {
    if (!document.body) return;
    const onAi = isAiRoute();
    document.body.classList.toggle("obshub-ai-route", onAi);
    const main = document.querySelector("main");
    if (main) {
      const hasExpandBtn = onAi && Boolean(main.querySelector(":scope > button.absolute.left-3.top-3"));
      main.classList.toggle("obshub-ai-sidebar-collapsed", hasExpandBtn);
    }
    if (onAi) {
      ensureStyles();
      mountAiArchiveSidebarEntry();
      syncArchivedChatHeaderBanner();
      if (!aiArchiveState.bootstrapped && localStorage.getItem("access_token")) {
        bootstrapAiArchiveState();
      }
    }
  }

  /* v0.4.3: 查看已归档会话时，在原生空白标题栏回填真实会话标题 +「已归档」徽标 + 一键「恢复到列表」按钮 */
  function syncArchivedChatHeaderBanner() {
    const main = document.querySelector("main");
    const header = main && main.querySelector(":scope > div.flex.h-full > div.h-12.border-b");
    if (!header) return;
    const oldBanner = document.getElementById("obshub-ai-archived-header-pill");
    const curId = currentAiChatIdFromUrl();
    const archivedItem = curId ? aiArchiveState.archivedList.find((x) => x.chat_id === curId) : null;
    if (!archivedItem) {
      if (oldBanner) oldBanner.remove();
      return;
    }
    let pill = oldBanner;
    if (!pill || !header.contains(pill)) {
      pill = document.createElement("div");
      pill.id = "obshub-ai-archived-header-pill";
      pill.style.cssText = "display:inline-flex;align-items:center;gap:8px;min-width:0;max-width:75%;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;";
      const firstSpan = header.querySelector(":scope > span");
      if (firstSpan && !(firstSpan.textContent || "").trim()) {
        firstSpan.style.display = "none";
      }
      header.insertBefore(pill, header.firstChild);
    }
    const title = archivedItem.title || "已归档会话";
    pill.innerHTML =
      '<span class="oaa-tag is-auto" style="flex-shrink:0;">已归档</span>' +
      '<span style="font-weight:600;font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="' + escHtml(title) + '">' + escHtml(title) + "</span>" +
      '<button type="button" class="oac-btn" id="obshubRestoreCurrentArchivedBtn" style="flex-shrink:0;height:24px;padding:0 8px;">恢复到列表</button>';
    const restoreBtn = pill.querySelector("#obshubRestoreCurrentArchivedBtn");
    if (restoreBtn) {
      restoreBtn.onclick = () => handleUnarchiveSingleChat(archivedItem.chat_id, title);
    }
  }

  function scheduleSyncAiLayout() {
    if (aiArchiveState.syncLayoutTimer) return;
    aiArchiveState.syncLayoutTimer = setTimeout(() => {
      aiArchiveState.syncLayoutTimer = null;
      syncAiRouteLayout();
      if (alertCornerState.items && alertCornerState.items.length) mountSidebarAlertBadge();
      if (alertCornerState.sslUrgent3d && alertCornerState.sslUrgent3d.count > 0) renderSidebarSslBadge();
    }, 60);
  }

  const origWindowFetch = typeof window.fetch === "function" ? window.fetch.bind(window) : null;

  async function fetchArchiveMetaFromBff() {
    const tok = localStorage.getItem("access_token") || "";
    if (!tok || !origWindowFetch) return null;
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), 3000) : null;
    try {
      const r = await origWindowFetch("/rd/ai/chat-archives", {
        method: "GET",
        headers: { Accept: "application/json", Authorization: "Bearer " + tok },
        signal: ctrl ? ctrl.signal : undefined,
      });
      if (!r.ok) return null;
      return await r.json();
    } catch (_) {
      return null;
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  async function postArchiveBff(path, payload) {
    const tok = localStorage.getItem("access_token") || "";
    if (!tok || !origWindowFetch) return { ok: false, data: { error: "未登录" } };
    try {
      const r = await origWindowFetch(path, {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
          Authorization: "Bearer " + tok,
        },
        body: JSON.stringify(payload || {}),
      });
      const data = await r.json().catch(() => ({}));
      return { ok: r.ok, status: r.status, data };
    } catch (err) {
      return { ok: false, status: 0, data: { error: String(err) } };
    }
  }

  function applyArchiveMetadata(meta) {
    if (!meta || typeof meta !== "object") return;
    if (Number(meta.default_limit) > 0) aiArchiveState.limit = Number(meta.default_limit);
    aiArchiveState.archivedMeta = new Map();
    (meta.archived || []).forEach((it) => {
      if (it && it.chat_id) aiArchiveState.archivedMeta.set(String(it.chat_id), it);
    });
    aiArchiveState.exemptIds = new Set((meta.exempt_ids || []).map(String));
  }

  function partitionChatHistory(rawList) {
    const sorted = (Array.isArray(rawList) ? rawList.slice() : []).sort(
      (a, b) => Number((b && b.last_update) || 0) - Number((a && a.last_update) || 0)
    );
    aiArchiveState.allChats = sorted;
    const limit = aiArchiveState.limit || 30;
    const active = [];
    const archived = [];
    const newAutoOverflow = [];
    let countedNonExempt = 0;

    sorted.forEach((c) => {
      const cid = String((c && c.chat_id) || "");
      if (!cid) return;
      const meta = aiArchiveState.archivedMeta.get(cid);
      if (meta || aiArchiveState.hiddenChatIds.has(cid)) {
        archived.push({
          chat_id: cid,
          title: (c && c.title) || (meta && meta.title_snapshot) || "新会话",
          last_update: Number((c && c.last_update) || 0),
          reason: (meta && meta.reason) || "manual",
          archived_at: Number((meta && meta.archived_at) || (c && c.last_update) || 0),
        });
        return;
      }
      if (aiArchiveState.exemptIds.has(cid)) {
        active.push(c);
        return;
      }
      if (countedNonExempt < limit) {
        countedNonExempt += 1;
        active.push(c);
      } else {
        const nowSec = Math.floor(Date.now() / 1000);
        const item = {
          chat_id: cid,
          title: (c && c.title) || "新会话",
          last_update: Number((c && c.last_update) || 0),
          reason: "auto_overflow",
          archived_at: nowSec,
        };
        archived.push(item);
        aiArchiveState.archivedMeta.set(cid, {
          chat_id: cid,
          reason: "auto_overflow",
          title_snapshot: item.title,
          archived_at: nowSec,
        });
        newAutoOverflow.push({ chat_id: cid, title: item.title, reason: "auto_overflow" });
      }
    });

    aiArchiveState.activeList = active;
    aiArchiveState.archivedList = archived;
    if (newAutoOverflow.length) {
      postArchiveBff("/rd/ai/chat-archives/archive", { items: newAutoOverflow });
    }
    setTimeout(() => {
      mountAiArchiveSidebarEntry();
      syncArchivedChatHeaderBanner();
      if (aiArchiveState.drawerOpen) renderAiArchiveDrawer();
    }, 30);
    return active;
  }

  // Wrap window.fetch once so Nightingale's native GET /api/n9e/assistant/chat/history returns active sessions only
  if (origWindowFetch && !window.__obshubAiFetchHooked) {
    window.__obshubAiFetchHooked = true;
    window.fetch = async function (input, init) {
      const urlStr = typeof input === "string" ? input : (input && input.url) || "";
      const method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
      let pathname = "";
      try {
        pathname = new URL(urlStr, window.location.origin).pathname;
      } catch (_) {}

      const resp = await origWindowFetch(input, init);
      if (method === "GET" && pathname === "/api/n9e/assistant/chat/history" && resp.ok) {
        try {
          const cloned = resp.clone();
          const json = await cloned.json();
          if (json && Array.isArray(json.dat)) {
            aiArchiveState.bootstrapped = true;
            const meta = await fetchArchiveMetaFromBff();
            if (meta) {
              applyArchiveMetadata(meta);
              const active = partitionChatHistory(json.dat);
              const outBody = JSON.stringify(Object.assign({}, json, { dat: active }));
              const headers = new Headers(resp.headers);
              headers.set("Content-Type", "application/json; charset=utf-8");
              headers.delete("content-length");
              return new Response(outBody, { status: resp.status, statusText: resp.statusText, headers });
            }
          }
        } catch (_) {
          // Graceful degradation: fall back to unmodified native response
        }
      }
      return resp;
    };
  }

  async function bootstrapAiArchiveState() {
    if (aiArchiveState.bootstrapped || !origWindowFetch) return;
    aiArchiveState.bootstrapped = true;
    const tok = localStorage.getItem("access_token") || "";
    if (!tok) return;
    try {
      const [hResp, meta] = await Promise.all([
        origWindowFetch("/api/n9e/assistant/chat/history", {
          headers: { Accept: "application/json", Authorization: "Bearer " + tok },
        }),
        fetchArchiveMetaFromBff(),
      ]);
      if (!hResp.ok || !meta) return;
      const hJson = await hResp.json();
      if (hJson && Array.isArray(hJson.dat)) {
        applyArchiveMetadata(meta);
        partitionChatHistory(hJson.dat);
        hideArchivedRowsInDom();
      }
    } catch (_) {}
  }

  /* v0.4.3: 定位完整聊天行 div.group，并在该日期分组 <section> 全部隐藏时同步折叠空日期标题 */
  function hideChatRowAndEmptySection(rowEl) {
    if (!rowEl) return;
    rowEl.style.display = "none";
    rowEl.dataset.obshubArchivedHidden = "1";
    const section = rowEl.closest("section");
    if (section) {
      const rows = Array.from(section.querySelectorAll("div.group"));
      const anyVisible = rows.some((r) => r.style.display !== "none" && r.dataset.obshubArchivedHidden !== "1");
      if (!anyVisible) section.style.display = "none";
    }
  }

  function hideArchivedRowsInDom() {
    const aside = findAiSidebarEl();
    if (!aside || !aiArchiveState.archivedList.length) return;
    const archivedTitles = new Set(aiArchiveState.archivedList.map((x) => (x.title || "").trim()).filter(Boolean));
    const activeTitles = new Set(aiArchiveState.activeList.map((x) => (x.title || "").trim()).filter(Boolean));
    const moreBtns = Array.from(
      aside.querySelectorAll('button[aria-label="更多会话操作"], button[aria-label="More conversation actions"]')
    );
    moreBtns.forEach((btn) => {
      const row = btn.closest("div.group") || (btn.parentElement && btn.parentElement.parentElement);
      if (!row) return;
      const txt = (row.textContent || "").trim();
      if (txt && archivedTitles.has(txt) && !activeTitles.has(txt)) {
        hideChatRowAndEmptySection(row);
      }
    });
  }

  function mountAiArchiveSidebarEntry() {
    const aside = findAiSidebarEl();
    if (!aside) return;
    let wrap = document.getElementById("obshub-ai-archive-wrap");
    if (!wrap || !aside.contains(wrap)) {
      wrap = document.createElement("div");
      wrap.id = "obshub-ai-archive-wrap";
      wrap.innerHTML =
        '<button type="button" id="obshub-ai-archive-btn" title="查看、恢复或删除已归档的历史会话">' +
        '<span style="display:inline-flex;align-items:center;gap:6px;">' +
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg>' +
        '<span>已归档会话</span></span>' +
        '<span class="oaa-count" id="obshub-ai-archive-count">0</span>' +
        "</button>";
      aside.appendChild(wrap);
      const btn = wrap.querySelector("#obshub-ai-archive-btn");
      if (btn) {
        btn.onclick = () => {
          aiArchiveState.drawerOpen = true;
          renderAiArchiveDrawer();
        };
      }
    }
    const cnt = document.getElementById("obshub-ai-archive-count");
    if (cnt) cnt.textContent = String(aiArchiveState.archivedList.length);
  }

  // Capture clicks on the "..." button of active chat rows so we know which chat_id the dropdown belongs to
  document.addEventListener(
    "click",
    (ev) => {
      if (!isAiRoute()) return;
      const btn = ev.target && ev.target.closest
        ? ev.target.closest('button[aria-label="更多会话操作"], button[aria-label="More conversation actions"]')
        : null;
      if (!btn) return;
      const aside = findAiSidebarEl();
      if (!aside || !aside.contains(btn)) return;
      const visibleBtns = Array.from(
        aside.querySelectorAll('button[aria-label="更多会话操作"], button[aria-label="More conversation actions"]')
      ).filter((b) => {
        const p = b.closest("div.group") || (b.parentElement && b.parentElement.parentElement);
        return p && p.style.display !== "none" && p.dataset.obshubArchivedHidden !== "1";
      });
      const idx = visibleBtns.indexOf(btn);
      const row = btn.closest("div.group") || (btn.parentElement && btn.parentElement.parentElement);
      const rowText = (row ? row.textContent : "").trim();
      let matched = (idx >= 0 && aiArchiveState.activeList[idx]) || null;
      if (matched && rowText && matched.title && !matched.title.startsWith(rowText.slice(0, 10)) && !rowText.startsWith(matched.title.slice(0, 10))) {
        const byText = aiArchiveState.activeList.find((c) => c && c.title && (c.title.trim() === rowText || c.title.trim().startsWith(rowText.replace(/\.\.\.$/, ""))));
        if (byText) matched = byText;
      }
      if (!matched && rowText) {
        matched = aiArchiveState.activeList.find((c) => c && c.title && c.title.trim().includes(rowText.slice(0, 12))) || null;
      }
      aiArchiveState.pendingMenuChat = matched ? { chat: matched, rowEl: row } : null;
      setTimeout(injectArchiveOptionIntoDropdown, 40);
      setTimeout(injectArchiveOptionIntoDropdown, 140);
    },
    true
  );

  function injectArchiveOptionIntoDropdown() {
    if (!isAiRoute() || !aiArchiveState.pendingMenuChat) return;
    const menus = Array.from(document.querySelectorAll(".ant-dropdown:not(.ant-dropdown-hidden) .ant-dropdown-menu"));
    for (const menu of menus) {
      const txt = menu.textContent || "";
      if (txt.indexOf("重命名") === -1 && txt.indexOf("分享会话") === -1 && txt.indexOf("Rename") === -1 && txt.indexOf("Share conversation") === -1) {
        continue;
      }
      if (menu.querySelector('[data-obshub-archive-item="1"]')) continue;
      const li = document.createElement("li");
      li.className = "ant-dropdown-menu-item";
      li.setAttribute("role", "menuitem");
      li.dataset.obshubArchiveItem = "1";
      li.innerHTML =
        '<span class="ant-dropdown-menu-title-content" style="display:inline-flex;align-items:center;gap:8px;">' +
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg>' +
        "<span>归档会话</span></span>";
      li.onclick = (e) => {
        e.preventDefault();
        e.stopPropagation();
        const target = aiArchiveState.pendingMenuChat;
        const dd = menu.closest(".ant-dropdown");
        if (dd) dd.classList.add("ant-dropdown-hidden");
        if (target && target.chat) {
          handleArchiveSingleChat(target.chat, target.rowEl);
        }
      };
      menu.appendChild(li);
    }
  }

  async function handleArchiveSingleChat(chat, rowEl) {
    const cid = String(chat.chat_id || "");
    if (!cid) return;
    const title = String(chat.title || "新会话");
    const { ok, data } = await postArchiveBff("/rd/ai/chat-archives/archive", {
      items: [{ chat_id: cid, title, reason: "manual" }],
    });
    if (!ok) {
      showGlobalToast("归档失败：" + ((data && data.error) || "请稍后重试"));
      return;
    }
    applyArchiveMetadata(data);
    aiArchiveState.hiddenChatIds.add(cid);
    hideChatRowAndEmptySection(rowEl);
    partitionChatHistory(aiArchiveState.allChats);
    showGlobalToast("已归档会话「" + title.slice(0, 22) + (title.length > 22 ? "…" : "") + "」", "查看归档", () => {
      aiArchiveState.drawerOpen = true;
      renderAiArchiveDrawer();
    });
  }

  async function handleUnarchiveSingleChat(chatId, title) {
    const { ok, data } = await postArchiveBff("/rd/ai/chat-archives/unarchive", { chat_id: chatId, title });
    if (!ok) {
      showGlobalToast("恢复失败：" + ((data && data.error) || "请稍后重试"));
      return;
    }
    applyArchiveMetadata(data);
    aiArchiveState.hiddenChatIds.delete(String(chatId));
    partitionChatHistory(aiArchiveState.allChats);
    renderAiArchiveDrawer();
    showGlobalToast("已恢复到活跃会话列表，正在同步侧栏…");
    // Reload chat list cleanly while staying on current chat
    setTimeout(() => { window.location.reload(); }, 450);
  }

  function ensureAiArchiveDrawer() {
    let mask = document.getElementById("obshub-ai-archive-mask");
    if (mask) return mask;
    ensureStyles();
    mask = document.createElement("div");
    mask.id = "obshub-ai-archive-mask";
    mask.innerHTML =
      '<div id="obshub-ai-archive-drawer" role="dialog" aria-label="已归档 AI 会话">' +
      '  <div class="oad-head">' +
      '    <h3><span>已归档会话</span><span class="oaa-count" id="oaaDrawerCount">0</span></h3>' +
      '    <button type="button" class="oad-btn" id="oaaCloseBtn" style="height:28px;padding:0 10px;">关闭</button>' +
      "  </div>" +
      '  <div class="oaa-toolbar">' +
      '    <input type="text" class="oaa-search" id="oaaSearchInput" placeholder="搜索已归档会话标题…" />' +
      '    <div class="oaa-rule-hint">' +
      '      <span id="oaaRuleText">默认规则：超过 30 条未归档会话自动归入此处</span>' +
      '      <button type="button" class="oaa-btn-danger" id="oaaBatchDelBtn" style="display:none;">清空全部归档</button>' +
      "    </div>" +
      "  </div>" +
      '  <div class="oaa-list" id="oaaListBody"></div>' +
      "</div>";
    document.body.appendChild(mask);
    mask.addEventListener("click", (e) => {
      if (e.target === mask) {
        aiArchiveState.drawerOpen = false;
        mask.classList.remove("is-open");
      }
    });
    document.getElementById("oaaCloseBtn").onclick = () => {
      aiArchiveState.drawerOpen = false;
      mask.classList.remove("is-open");
    };
    document.getElementById("oaaSearchInput").oninput = (e) => {
      aiArchiveState.searchQuery = (e.target.value || "").trim().toLowerCase();
      renderAiArchiveDrawer();
    };
    document.getElementById("oaaBatchDelBtn").onclick = () => {
      if (!aiArchiveState.archivedList.length) return;
      openDeleteConfirmModal(aiArchiveState.archivedList.slice());
    };
    return mask;
  }

  function renderAiArchiveDrawer() {
    const mask = ensureAiArchiveDrawer();
    mask.classList.toggle("is-open", aiArchiveState.drawerOpen);
    if (!aiArchiveState.drawerOpen) return;

    const total = aiArchiveState.archivedList.length;
    document.getElementById("oaaDrawerCount").textContent = String(total);
    document.getElementById("oaaRuleText").textContent = `默认规则：超过 ${aiArchiveState.limit || 30} 条未归档会话自动归入此处`;
    const batchBtn = document.getElementById("oaaBatchDelBtn");
    batchBtn.style.display = total > 0 ? "inline-flex" : "none";

    const q = aiArchiveState.searchQuery;
    const filtered = q
      ? aiArchiveState.archivedList.filter((it) => (it.title || "").toLowerCase().includes(q))
      : aiArchiveState.archivedList;

    const body = document.getElementById("oaaListBody");
    if (!filtered.length) {
      body.innerHTML =
        '<div style="text-align:center;color:#94a3b8;padding:36px 12px;font-size:12.5px;">' +
        (total === 0 ? "暂无已归档会话。活跃会话超过 " + (aiArchiveState.limit || 30) + " 条后会自动收纳至此处。" : "未找到匹配的归档会话") +
        "</div>";
      return;
    }

    const curId = currentAiChatIdFromUrl();
    body.innerHTML = filtered
      .map((it, idx) => {
        const isAuto = it.reason === "auto_overflow";
        const isCurrent = curId && curId === it.chat_id;
        return `
          <div class="oaa-item" data-aidx="${idx}" ${isCurrent ? 'style="border-color:#6c53b1;"' : ""}>
            <div class="oaa-item-title" data-act="open">${escHtml(it.title || "新会话")}</div>
            <div class="oaa-item-meta">
              <span class="oaa-tag ${isAuto ? "is-auto" : ""}">${isAuto ? "超限自动归档" : "手动归档"}</span>
              <span>更新于 ${escHtml(formatArchiveTime(it.last_update || it.archived_at))}</span>
            </div>
            <div class="oaa-item-ops">
              <button type="button" class="oac-btn" data-act="open">查看对话</button>
              <button type="button" class="oac-btn" data-act="restore">恢复到列表</button>
              <button type="button" class="oaa-btn-danger" data-act="delete" style="margin-left:auto;">彻底删除</button>
            </div>
          </div>
        `;
      })
      .join("");

    body.querySelectorAll(".oaa-item").forEach((el) => {
      const item = filtered[Number(el.dataset.aidx)];
      if (!item) return;
      el.querySelectorAll("[data-act]").forEach((btn) => {
        btn.onclick = () => {
          const act = btn.dataset.act;
          if (act === "open") {
            aiArchiveState.drawerOpen = false;
            mask.classList.remove("is-open");
            window.location.href = "/obshub-ai/chat/" + encodeURIComponent(item.chat_id);
          } else if (act === "restore") {
            handleUnarchiveSingleChat(item.chat_id, item.title);
          } else if (act === "delete") {
            openDeleteConfirmModal([item]);
          }
        };
      });
    });
  }

  function openDeleteConfirmModal(targets) {
    if (!targets || !targets.length) return;
    let mask = document.getElementById("obshub-ai-del-mask");
    if (!mask) {
      ensureStyles();
      mask = document.createElement("div");
      mask.id = "obshub-ai-del-mask";
      mask.innerHTML =
        '<div id="obshub-ai-del-modal" role="alertdialog" aria-modal="true" aria-label="确认彻底删除会话">' +
        '  <div style="font-size:15px;font-weight:700;display:flex;align-items:center;gap:7px;">' +
        '    <span style="color:#dc2626;">⚠</span><span id="oaaDelTitle">确认彻底删除该会话？</span>' +
        "  </div>" +
        '  <div class="oaa-del-warn">彻底删除后，该会话的所有历史消息将从服务端永久清除且<strong>无法恢复</strong>，本次操作将记入审计日志。</div>' +
        '  <div class="oaa-del-target" id="oaaDelTarget"></div>' +
        '  <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px;">' +
        '    <button type="button" class="oad-btn" id="oaaDelCancelBtn">取消</button>' +
        '    <button type="button" class="oaa-btn-danger" id="oaaDelConfirmBtn" style="height:34px;padding:0 14px;font-size:12.5px;background:#dc2626;color:#fff;border-color:#dc2626;">确认彻底删除</button>' +
        "  </div>" +
        "</div>";
      document.body.appendChild(mask);
    }

    const isBatch = targets.length > 1;
    document.getElementById("oaaDelTitle").textContent = isBatch
      ? `确认彻底清空全部 ${targets.length} 条归档会话？`
      : "确认彻底删除该归档会话？";
    document.getElementById("oaaDelTarget").innerHTML = isBatch
      ? targets.slice(0, 6).map((t) => "• " + escHtml(t.title || "新会话")).join("<br/>") +
        (targets.length > 6 ? `<br/><span style="opacity:0.7;">… 及另外 ${targets.length - 6} 条会话</span>` : "")
      : escHtml(targets[0].title || "新会话");

    const cancelBtn = document.getElementById("oaaDelCancelBtn");
    const confirmBtn = document.getElementById("oaaDelConfirmBtn");
    confirmBtn.disabled = false;
    confirmBtn.textContent = "确认彻底删除";
    mask.classList.add("is-open");

    cancelBtn.onclick = () => { mask.classList.remove("is-open"); };
    confirmBtn.onclick = async () => {
      confirmBtn.disabled = true;
      confirmBtn.textContent = "正在删除…";
      const tok = localStorage.getItem("access_token") || "";
      const succeeded = [];
      let failedErr = "";
      for (const item of targets) {
        try {
          const r = await origWindowFetch("/api/n9e/assistant/chat/" + encodeURIComponent(item.chat_id), {
            method: "DELETE",
            headers: Object.assign({ Accept: "application/json" }, tok ? { Authorization: "Bearer " + tok } : {}),
          });
          const rJson = await r.json().catch(() => ({}));
          if (r.ok && !rJson.err) {
            succeeded.push({ chat_id: item.chat_id, title: item.title || "" });
          } else {
            failedErr = rJson.err || `HTTP ${r.status}`;
          }
        } catch (err) {
          failedErr = String(err);
        }
      }
      if (succeeded.length) {
        const delSet = new Set(succeeded.map((x) => x.chat_id));
        const { data } = await postArchiveBff("/rd/ai/chat-archives/purge-record", { items: succeeded });
        if (data && data.archived) applyArchiveMetadata(data);
        aiArchiveState.allChats = aiArchiveState.allChats.filter((c) => !delSet.has(String(c.chat_id || "")));
        delSet.forEach((cid) => aiArchiveState.hiddenChatIds.delete(cid));
        partitionChatHistory(aiArchiveState.allChats);
      }
      mask.classList.remove("is-open");
      renderAiArchiveDrawer();
      if (failedErr && !succeeded.length) {
        showGlobalToast("删除失败：" + failedErr);
      } else if (failedErr) {
        showGlobalToast(`已删除 ${succeeded.length} 条，部分失败：${failedErr}`);
      } else {
        showGlobalToast(`已彻底删除 ${succeeded.length} 条会话`);
        const curId = currentAiChatIdFromUrl();
        if (curId && succeeded.some((x) => x.chat_id === curId)) {
          window.location.href = "/obshub-ai";
        }
      }
    };
  }

  new MutationObserver(scheduleSyncAiLayout).observe(document.documentElement, {
    childList: true,
    subtree: true,
  });
  window.addEventListener("popstate", scheduleSyncAiLayout);
  ["pushState", "replaceState"].forEach((fn) => {
    const prev = history[fn];
    if (typeof prev === "function") {
      history[fn] = function () {
        const ret = prev.apply(this, arguments);
        setTimeout(syncAiRouteLayout, 40);
        setTimeout(syncAiRouteLayout, 220);
        return ret;
      };
    }
  });
  setTimeout(syncAiRouteLayout, 100);
  setTimeout(syncAiRouteLayout, 700);
})();
