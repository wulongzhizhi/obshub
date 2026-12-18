(function () {
  "use strict";

  const YXL_GROUPS = [
    {
      id: "yxl-log-mgmt",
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
      id: "yxl-log-collect",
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
    }
  ];

  const CHEVRON_SVG =
    '<svg width="1em" height="1em" fill="currentColor" viewBox="0 0 24 24"><path d="m14.471 11.529-3.333-3.334a.667.667 0 0 0-.943.943L13.057 12l-2.862 2.862a.668.668 0 0 0 .47 1.146.668.668 0 0 0 .473-.203l3.333-3.334a.666.666 0 0 0 0-.942Z"></path></svg>';

  let activeHref = null;
  const openState = { "yxl-log-mgmt": true, "yxl-log-collect": false };

  function ensureStyles() {
    if (document.getElementById("n9e-yxl-menu-style")) return;
    const style = document.createElement("style");
    style.id = "n9e-yxl-menu-style";
    style.textContent = `
      .n9e-yxl-group .n9e-yxl-chev { transition: transform 150ms ease; display: inline-flex; }
      .n9e-yxl-group.is-open .n9e-yxl-chev { transform: rotate(90deg); }
      .n9e-yxl-subitem.is-active {
        background: var(--fc-sidemenu-item-active-bg, rgba(108, 83, 177, 0.14)) !important;
        font-weight: 600;
      }
      .n9e-yxl-subitem.is-active span {
        color: var(--fc-sidemenu-item-active-text, #6c53b1) !important;
      }
      #n9e-yxl-pane {
        position: absolute;
        inset: 0;
        width: 100%;
        height: 100%;
        z-index: 40;
        background: #0b1322;
        display: none;
      }
      #n9e-yxl-pane iframe {
        width: 100%;
        height: 100%;
        border: none;
        display: block;
      }
    `;
    document.head.appendChild(style);
  }

  function getContentHost() {
    return document.querySelector("#root > div > div.content");
  }

  function showYxlPage(href) {
    const content = getContentHost();
    if (!content) return;
    if (getComputedStyle(content).position === "static") {
      content.style.position = "relative";
    }
    let pane = document.getElementById("n9e-yxl-pane");
    if (!pane) {
      pane = document.createElement("div");
      pane.id = "n9e-yxl-pane";
      pane.innerHTML = '<iframe id="n9e-yxl-iframe" title="YXL"></iframe>';
      content.appendChild(pane);
    }
    const iframe = pane.querySelector("iframe");
    const targetUrl = href + (href.includes("?") ? "&" : "?") + "embed=1";
    if (iframe.getAttribute("src") !== targetUrl) {
      iframe.setAttribute("src", targetUrl);
    }
    pane.style.display = "block";
    activeHref = href;
    updateActiveClasses();
  }

  function hideYxlPage() {
    const pane = document.getElementById("n9e-yxl-pane");
    if (pane) pane.style.display = "none";
    activeHref = null;
    updateActiveClasses();
  }

  function updateActiveClasses() {
    document.querySelectorAll(".n9e-yxl-subitem").forEach((a) => {
      a.classList.toggle("is-active", a.dataset.yxlHref === activeHref);
    });
  }

  function buildGroupEl(group) {
    const wrap = document.createElement("div");
    wrap.className = "w-full n9e-yxl-group" + (openState[group.id] ? " is-open" : "");
    wrap.dataset.yxlGroup = group.id;

    const header = document.createElement("div");
    header.className =
      "group flex h-8 cursor-pointer items-center justify-between rounded-md px-3 transition-colors duration-75 text-[var(--fc-sidemenu-item-text)] hover:bg-[var(--fc-sidemenu-item-hover-bg)]";
    header.innerHTML = `
      <div class="flex min-w-0 flex-1 items-center gap-2.5">
        <div class="inline-flex h-[16px] w-[16px] shrink-0 items-center justify-center text-[var(--fc-sidemenu-item-icon)] group-hover:text-[var(--fc-sidemenu-item-hover-text)]">
          ${group.icon}
        </div>
        <span class="flex-1 text-left truncate text-[13px] leading-[18px] tracking-normal text-[var(--fc-sidemenu-item-text)] group-hover:text-[var(--fc-sidemenu-item-hover-text)]">${group.title}</span>
      </div>
      <span role="img" class="anticon shrink-0 transition text-[var(--fc-sidemenu-item-icon)] n9e-yxl-chev" style="font-size: 24px;">${CHEVRON_SVG}</span>
    `;

    const subWrap = document.createElement("div");
    subWrap.className = "mt-0 overflow-hidden transition-height";
    subWrap.style.height = openState[group.id] ? "auto" : "0px";

    const list = document.createElement("div");
    list.className = "ml-4 pl-3 pt-0.5 space-y-0.5 border-l border-fc-300/80";

    group.items.forEach((item) => {
      const a = document.createElement("a");
      a.className =
        "n9e-yxl-subitem group relative flex min-w-0 cursor-pointer items-center transition-colors duration-75 h-7 rounded-md w-full px-3 hover:bg-[var(--fc-sidemenu-item-hover-bg)]";
      a.href = "#" + item.href;
      a.dataset.yxlHref = item.href;
      a.innerHTML = `<span class="flex-1 text-left truncate text-[13px] leading-[18px] tracking-normal text-[var(--fc-sidemenu-subitem-text)] group-hover:text-[var(--fc-sidemenu-item-hover-text)]">${item.title}</span>`;
      a.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        showYxlPage(item.href);
      });
      list.appendChild(a);
    });

    subWrap.appendChild(list);

    header.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const next = !openState[group.id];
      openState[group.id] = next;
      wrap.classList.toggle("is-open", next);
      subWrap.style.height = next ? "auto" : "0px";
    });

    wrap.appendChild(header);
    wrap.appendChild(subWrap);
    return wrap;
  }

  function injectMenus() {
    ensureStyles();
    const side = document.getElementById("#tailwind");
    if (!side) return;
    if (side.querySelector('[data-yxl-group="yxl-log-mgmt"]')) return;

    const groups = Array.from(side.querySelectorAll("div.w-full"));
    const anchor = groups.find(
      (g) => g.firstElementChild && g.firstElementChild.textContent.trim() === "数据查询"
    );
    if (!anchor || !anchor.parentElement) return;

    const frag = document.createDocumentFragment();
    YXL_GROUPS.forEach((g) => frag.appendChild(buildGroupEl(g)));
    anchor.insertAdjacentElement("afterend", frag.firstChild);
    const firstInserted = side.querySelector('[data-yxl-group="yxl-log-mgmt"]');
    if (firstInserted && frag.firstChild) {
      firstInserted.insertAdjacentElement("afterend", frag.firstChild);
    }

    // Hide embedded YXL pane whenever user clicks any native Nightingale sidebar item
    if (!side.dataset.yxlBound) {
      side.dataset.yxlBound = "1";
      side.addEventListener("click", (e) => {
        if (!e.target.closest(".n9e-yxl-group")) {
          const link = e.target.closest("a");
          if (link) hideYxlPage();
        }
      });
    }
  }

  const observer = new MutationObserver(() => injectMenus());
  observer.observe(document.documentElement, { childList: true, subtree: true });
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", injectMenus);
  } else {
    injectMenus();
  }
})();
