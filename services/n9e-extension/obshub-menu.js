/* ObsHub Nightingale Sidebar Extension v0.2.0
 * - Mounts 日志管理 (9 pages), 日志采集 (7 pages), 证书管理 into Nightingale native sidebar
 * - Real-time Light/Dark theme synchronization into embedded iframes
 */
(function () {
  "use strict";

  const OBSHUB_GROUPS = [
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
    }
  ];

  const CHEVRON_SVG =
    '<svg width="1em" height="1em" fill="currentColor" viewBox="0 0 24 24"><path d="m14.471 11.529-3.333-3.334a.667.667 0 0 0-.943.943L13.057 12l-2.862 2.862a.668.668 0 0 0 .47 1.146.668.668 0 0 0 .473-.203l3.333-3.334a.666.666 0 0 0 0-.942Z"></path></svg>';

  let activeHref = null;
  const openState = { "obshub-log-mgmt": true, "obshub-log-collect": false, "obshub-ssl": false };

  function currentTheme() {
    return document.body && document.body.classList.contains("theme-dark") ? "dark" : "light";
  }

  function syncIframeTheme() {
    const theme = currentTheme();
    const pane = document.getElementById("obshub-pane");
    if (pane) pane.style.background = theme === "dark" ? "#0c0c0e" : "#f7f7f8";
    const iframe = document.getElementById("obshub-iframe");
    if (iframe && iframe.contentDocument && iframe.contentDocument.documentElement) {
      iframe.contentDocument.documentElement.dataset.n9eTheme = theme;
    }
  }

  function ensureStyles() {
    if (document.getElementById("obshub-menu-style")) return;
    const style = document.createElement("style");
    style.id = "obshub-menu-style";
    style.textContent = `
      .obshub-group .obshub-chev { transition: transform 150ms ease; display: inline-flex; }
      .obshub-group.is-open .obshub-chev { transform: rotate(90deg); }
      .obshub-subitem.is-active { background: var(--fc-sidemenu-item-active-bg, rgba(108, 83, 177, 0.14)) !important; font-weight: 600; }
      .obshub-subitem.is-active span { color: var(--fc-sidemenu-item-active-text, #6c53b1) !important; }
      #obshub-pane { position: absolute; inset: 0; width: 100%; height: 100%; z-index: 40; background: var(--fc-fill-1, #fff); display: none; }
      #obshub-pane iframe { width: 100%; height: 100%; border: none; display: block; }
    `;
    document.head.appendChild(style);
  }

  function showEmbedded(href) {
    const content = document.querySelector("#root > div > div.content");
    if (!content) return;
    if (getComputedStyle(content).position === "static") content.style.position = "relative";
    let pane = document.getElementById("obshub-pane");
    if (!pane) {
      pane = document.createElement("div");
      pane.id = "obshub-pane";
      pane.innerHTML = '<iframe id="obshub-iframe" title="ObsHub"></iframe>';
      content.appendChild(pane);
      pane.querySelector("iframe").addEventListener("load", syncIframeTheme);
    }
    const iframe = pane.querySelector("iframe");
    const theme = currentTheme();
    const target = href + (href.includes("?") ? "&" : "?") + "embed=1&theme=" + theme;
    if (iframe.getAttribute("src") !== target) iframe.setAttribute("src", target);
    pane.style.display = "block";
    syncIframeTheme();
    activeHref = href;
    document.querySelectorAll(".obshub-subitem").forEach((a) => a.classList.toggle("is-active", a.dataset.href === activeHref));
  }

  function hideEmbedded() {
    const pane = document.getElementById("obshub-pane");
    if (pane) pane.style.display = "none";
    activeHref = null;
    document.querySelectorAll(".obshub-subitem").forEach((a) => a.classList.remove("is-active"));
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
      openState[group.id] = !openState[group.id];
      wrap.classList.toggle("is-open", openState[group.id]);
      subWrap.style.height = openState[group.id] ? "auto" : "0px";
    });

    wrap.appendChild(header);
    wrap.appendChild(subWrap);
    return wrap;
  }

  function inject() {
    ensureStyles();
    const side = document.getElementById("#tailwind");
    if (!side || side.querySelector('[data-obshub-group="obshub-log-mgmt"]')) return;
    const anchor = Array.from(side.querySelectorAll("div.w-full")).find(
      (g) => g.firstElementChild && g.firstElementChild.textContent.trim() === "数据查询"
    );
    if (!anchor) return;
    let cursor = anchor;
    OBSHUB_GROUPS.forEach((g) => {
      const el = buildGroup(g);
      cursor.insertAdjacentElement("afterend", el);
      cursor = el;
    });
    if (!side.dataset.obshubBound) {
      side.dataset.obshubBound = "1";
      side.addEventListener("click", (e) => {
        if (!e.target.closest(".obshub-group") && e.target.closest("a")) hideEmbedded();
      });
    }
  }

  new MutationObserver(inject).observe(document.documentElement, { childList: true, subtree: true });
  if (document.body) {
    new MutationObserver(syncIframeTheme).observe(document.body, { attributes: true, attributeFilter: ["class"] });
  } else {
    document.addEventListener("DOMContentLoaded", () => {
      if (document.body) {
        new MutationObserver(syncIframeTheme).observe(document.body, { attributes: true, attributeFilter: ["class"] });
      }
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", inject);
  else inject();
})();
