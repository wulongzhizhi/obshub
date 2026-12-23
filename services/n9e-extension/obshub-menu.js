/* ObsHub Nightingale Sidebar Extension v0.3.23 (auto-synced with VERSION)
 * - Mounts 监控驾驶舱 (4 views), 日志管理 (9 pages), 日志采集 (7 pages), 证书管理, 链路追踪 (/trace-console) into Nightingale native sidebar
 * - Mounts inside Nightingale's [data-radix-scroll-area-viewport] so expanded menus scroll natively without clipping
 * - Supports cross-iframe Trace <-> Log navigation (obshub-open-trace / obshub-open-logs / hashchange) with active menu highlight
 * - Quad Keep-Alive iframes (Cockpit + Log SPA + SSL console + Trace console) — zero reload & instant tab switching
 * - Triple-guard injection (characterData + SPA history hook + boot fallback) so menus render on first visit/login
 * - Collapsed by default with localStorage persistence + real-time Light/Dark theme sync
 * - v0.3.18-opt: Event-driven brand sync (debounced MutationObserver + SPA hooks, zero setInterval polling, scoped to sidebar/header)
 */
(function () {
  "use strict";

  const OBSHUB_GROUPS = [
    {
      id: "obshub-onboarding",
      title: "快速接入",
      icon: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"/><path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"/><path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0"/><path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5"/></svg>',
      items: [
        { title: "快速接入业务", href: "/view/onboarding" }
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
    ["obshub-iframe-log", "obshub-iframe-ssl", "obshub-iframe-cockpit", "obshub-iframe-trace", "obshub-iframe-onboarding", "obshub-iframe-self-healing"].forEach((id) => {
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
        '<iframe id="obshub-iframe-self-healing" title="ObsHub Self Healing"></iframe>';
      content.appendChild(pane);
      ["obshub-iframe-log", "obshub-iframe-ssl", "obshub-iframe-cockpit", "obshub-iframe-trace", "obshub-iframe-onboarding", "obshub-iframe-self-healing"].forEach((id) => {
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
      !h.startsWith("/view/self-healing")
    ) {
      initHref = h;
    }
    logFrame.setAttribute(
      "src",
      initHref + (initHref.includes("?") ? "&" : "?") + "embed=1&theme=" + currentTheme()
    );
  }

  function showEmbedded(href) {
    syncAuthCookie();
    const pane = ensurePane();
    if (!pane) return;
    const logFrame = document.getElementById("obshub-iframe-log");
    const sslFrame = document.getElementById("obshub-iframe-ssl");
    const cockpitFrame = document.getElementById("obshub-iframe-cockpit");
    const traceFrame = document.getElementById("obshub-iframe-trace");
    const onbFrame = document.getElementById("obshub-iframe-onboarding");
    const healFrame = document.getElementById("obshub-iframe-self-healing");
    const bar = document.getElementById("obshub-loading-bar");
    const theme = currentTheme();
    const isOnboarding = href === "/view/onboarding" || href.startsWith("/view/onboarding?");
    const isSelfHealing = href === "/view/self-healing" || href.startsWith("/view/self-healing?");
    const isCockpit = href === "/view/cockpit" || href.startsWith("/view/cockpit?");
    const isTrace = href === "/trace-console" || href.startsWith("/trace-console?") || href.startsWith("/jaeger/");
    const isLog = !isOnboarding && !isSelfHealing && !isCockpit && !isTrace && href.startsWith("/view/");

    pane.style.display = "block";
    const allFrames = [logFrame, sslFrame, cockpitFrame, traceFrame, onbFrame, healFrame];
    if (isOnboarding) {
      allFrames.forEach((f) => f && f.classList.remove("is-visible"));
      onbFrame.classList.add("is-visible");
      const target = href + (href.includes("?") ? "&" : "?") + "embed=1&theme=" + theme;
      if (!onbFrame.getAttribute("src")) {
        if (bar) bar.style.display = "block";
        onbFrame.setAttribute("src", target);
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
        if (curSrc && curSrc === targetSrc && logFrame.dataset.loaded !== "1") {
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
    ensureStyles();
    const side = document.getElementById("#tailwind");
    if (!side) return false;

    const existing = side.querySelector('[data-obshub-group="obshub-cockpit"]');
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
    OBSHUB_GROUPS.forEach((g) => {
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

  if (document.body) {
    new MutationObserver(syncIframeTheme).observe(document.body, { attributes: true, attributeFilter: ["class"] });
  } else {
    document.addEventListener("DOMContentLoaded", () => {
      if (document.body) {
        new MutationObserver(syncIframeTheme).observe(document.body, { attributes: true, attributeFilter: ["class"] });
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

  function showGlobalToast(message, actionText, actionHref) {
    ensureStyles();
    let el = document.getElementById("obshub-global-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "obshub-global-toast";
      document.body.appendChild(el);
    }
    el.innerHTML = "<span>" + escHtml(message) + "</span>" +
      (actionText && actionHref ? '<a id="obshubToastAct">' + escHtml(actionText) + "</a>" : "");
    const act = document.getElementById("obshubToastAct");
    if (act) {
      act.onclick = (e) => {
        e.preventDefault();
        hideEmbedded();
        if (window.location.pathname !== actionHref) window.location.href = actionHref;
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
          <button type="button" class="oad-btn" id="oadCloseBtn" style="height:28px;padding:0 10px;">✕</button>
        </div>
        <div class="oad-body">
          <div class="oad-msg" id="oadMsg"></div>
          <div class="oad-field">
            <label for="oadIntent">1. 选择故障症状模板 *</label>
            <select id="oadIntent">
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

    const syncIntentFields = (resetDefault) => {
      const intent = document.getElementById("oadIntent").value;
      const units = { trace_error_rate: "(%)", trace_p95_latency: "(ms)", log_error_burst: "(条/5m)", host_resource_high: "(%)", ssl_expiry_soon: "(天)" };
      const defaults = { trace_error_rate: 5, trace_p95_latency: 500, log_error_burst: 20, host_resource_high: 85, ssl_expiry_soon: 15 };
      const labels = { trace_error_rate: "2. 业务服务名 *", trace_p95_latency: "2. 业务服务名 *", log_error_burst: "2. 业务服务 / 日志库 *", host_resource_high: "2. 服务器主机名 (ident) *", ssl_expiry_soon: "2. SSL 域名（* 表示全部）*" };
      document.getElementById("oadUnit").textContent = units[intent] || "";
      document.getElementById("oadTargetLbl").textContent = labels[intent] || "2. 监控对象 *";
      if (resetDefault && defaults[intent] !== undefined) {
        document.getElementById("oadThreshold").value = String(defaults[intent]);
      }
      document.getElementById("oadExtraSpan").style.display = (intent === "trace_error_rate" || intent === "trace_p95_latency") ? "block" : "none";
      document.getElementById("oadExtraKw").style.display = intent === "log_error_burst" ? "block" : "none";
      document.getElementById("oadExtraMetric").style.display = intent === "host_resource_high" ? "block" : "none";
    };

    const collectPayload = () => ({
      intent: document.getElementById("oadIntent").value,
      target_name: document.getElementById("oadTarget").value.trim(),
      env: document.getElementById("oadEnv").value.trim(),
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
})();
