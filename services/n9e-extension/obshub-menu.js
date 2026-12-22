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
    }
  ];

  const CHEVRON_SVG =
    '<svg width="1em" height="1em" fill="currentColor" viewBox="0 0 24 24"><path d="m14.471 11.529-3.333-3.334a.667.667 0 0 0-.943.943L13.057 12l-2.862 2.862a.668.668 0 0 0 .47 1.146.668.668 0 0 0 .473-.203l3.333-3.334a.666.666 0 0 0 0-.942Z"></path></svg>';

  let activeHref = null;
  let prewarmed = false;
  const OPEN_STORAGE_KEY = "obshub_menu_open_v2";
  const DEFAULT_OPEN_STATE = {
    "obshub-cockpit": false,
    "obshub-log-mgmt": false,
    "obshub-log-collect": false,
    "obshub-ssl": false,
    "obshub-trace": false,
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
    ["obshub-iframe-log", "obshub-iframe-ssl", "obshub-iframe-cockpit", "obshub-iframe-trace"].forEach((id) => {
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
      body.obshub-embed-active [id="#tailwind"] .side-menu-section-list > div:not(.obshub-group) a[aria-current="page"] {
        background: transparent !important;
        color: var(--fc-sidemenu-item-text) !important;
        font-weight: 400 !important;
      }
      #obshub-pane { position: absolute; inset: 0; width: 100%; height: 100%; z-index: 40; background: var(--fc-fill-1, #f7f7f8); display: none; }
      #obshub-pane iframe { width: 100%; height: 100%; border: none; display: none; }
      #obshub-pane iframe.is-visible { display: block; }
      #obshub-loading-bar { position: absolute; top: 0; left: 0; right: 0; height: 2px; z-index: 50; background: linear-gradient(90deg, #6c53b1, #9470ff, #6c53b1); background-size: 200% 100%; animation: obshubBar 1s linear infinite; display: none; }
      @keyframes obshubBar { 0% { background-position: 100% 0; } 100% { background-position: -100% 0; } }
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
        '<iframe id="obshub-iframe-trace" title="ObsHub Trace"></iframe>';
      content.appendChild(pane);
      ["obshub-iframe-log", "obshub-iframe-ssl", "obshub-iframe-cockpit", "obshub-iframe-trace"].forEach((id) => {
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
    logFrame.setAttribute("src", "/view/search?embed=1&theme=" + currentTheme());
  }

  function showEmbedded(href) {
    syncAuthCookie();
    const pane = ensurePane();
    if (!pane) return;
    const logFrame = document.getElementById("obshub-iframe-log");
    const sslFrame = document.getElementById("obshub-iframe-ssl");
    const cockpitFrame = document.getElementById("obshub-iframe-cockpit");
    const traceFrame = document.getElementById("obshub-iframe-trace");
    const bar = document.getElementById("obshub-loading-bar");
    const theme = currentTheme();
    const isCockpit = href === "/view/cockpit" || href.startsWith("/view/cockpit?");
    const isTrace = href === "/trace-console" || href.startsWith("/trace-console?") || href.startsWith("/jaeger/");
    const isLog = !isCockpit && !isTrace && href.startsWith("/view/");

    pane.style.display = "block";
    if (isTrace) {
      logFrame.classList.remove("is-visible");
      sslFrame.classList.remove("is-visible");
      cockpitFrame.classList.remove("is-visible");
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
      logFrame.classList.remove("is-visible");
      sslFrame.classList.remove("is-visible");
      traceFrame.classList.remove("is-visible");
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
      sslFrame.classList.remove("is-visible");
      cockpitFrame.classList.remove("is-visible");
      traceFrame.classList.remove("is-visible");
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
        if (logFrame.getAttribute("src") && logFrame.dataset.loaded !== "1") {
          logFrame.dataset.pendingHref = href;
          if (bar) bar.style.display = "block";
        } else {
          if (bar) bar.style.display = "block";
          logFrame.setAttribute("src", href + (href.includes("?") ? "&" : "?") + "embed=1&theme=" + theme);
        }
      }
    } else {
      logFrame.classList.remove("is-visible");
      cockpitFrame.classList.remove("is-visible");
      traceFrame.classList.remove("is-visible");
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
    } else if (e.data.type === "obshub-open-logs" && e.data.href && String(e.data.href).startsWith("/view/")) {
      showEmbedded(String(e.data.href));
    }
  });

  window.addEventListener("hashchange", () => {
    const h = window.location.hash ? window.location.hash.slice(1) : "";
    if (h.startsWith("/view/") || h.startsWith("/ssl-console") || h.startsWith("/trace-console")) {
      showEmbedded(h);
    }
  });
})();
