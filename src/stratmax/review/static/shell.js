// The StratMax app's menu (Phase 12b, D-111; top tabs since D-153): on every page, a bar of tabs across the top (Home,
// Ask and the menu's sections, each with an icon) and the sub-tabs of the current section under it. Also: the update
// bar, table alignment and icons in front of card titles.
"use strict";
(() => {
  // Top tabs (D-153): one bar across the top of every page with Home, Ask and the menu's sections, and under it the
  // sub-tabs of the section you are in. Replaces the left menu of D-111.
  const header = document.querySelector("header");
  const name = header && header.querySelector(":scope > strong");
  if (name) name.remove();
  const ic = (n) => (window.SMIcon ? window.SMIcon(n) : "");
  const top = document.createElement("nav");
  top.id = "topnav"; top.setAttribute("aria-label", "StratMax");
  top.innerHTML = '<a class="brand" href="/" title="Home"><img src="/static/stratmax.png" alt="">StratMax</a><div class="tabs-top" role="tablist"></div>';
  const sub = document.createElement("nav");
  sub.id = "subnav"; sub.setAttribute("aria-label", "Pages of this tab");
  sub.innerHTML = '<div class="tabs-sub"></div>';
  document.body.prepend(top, sub);
  document.body.classList.add("shellcol");
  // a page with nothing but its status line in the header (the Overview, the sections): the status joins the sub-tabs
  if (header && document.body.dataset.shell === "docked") {
    const status = header.querySelector("#status");
    if (status) sub.appendChild(status);
    if (!header.querySelector(":scope > :not(#status)")) header.remove();
  }
  // a newer StratMax (installed copies; at most one check a day, D-118)
  fetch("/api/update").then((r) => r.json()).then((u) => {
    if (!u.newer || sessionStorage.getItem("stratmax.update.hide") === u.latest) return;
    const bar = document.createElement("div");
    bar.id = "updatebar";
    bar.innerHTML = `StratMax ${u.latest} is available (you have ${u.current}). ` +
      (u.page ? `<a href="${u.page}" target="_blank" rel="noopener">What's new</a> ` : "") +
      (u.can_install ? '<button id="updnow">Update</button> ' : "") + '<button id="updlater">Later</button>';
    document.body.prepend(bar);
    const token = document.querySelector('meta[name="stratmax-token"]');
    if (u.can_install) document.getElementById("updnow").onclick = async () => {
      if (!confirm(`Download StratMax ${u.latest} from GitHub, check it and start its installer? Your StratMax folder stays as it is.`)) return;
      bar.textContent = "Downloading and checking the update...";
      try {
        const r = await fetch("/api/update/install", { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": token ? token.content : "" }, body: "{}" });
        const out = await r.json();
        bar.textContent = r.ok ? "The installer has started: follow it to finish the update." : out.error;
      } catch (e) { bar.textContent = String(e); }
    };
    document.getElementById("updlater").onclick = () => { sessionStorage.setItem("stratmax.update.hide", u.latest); bar.remove(); };
  }).catch(() => {});
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const here = location.pathname, query = new URLSearchParams(location.search), opt = query.get("o");
  const pathOf = (p) => p.split("?")[0];
  // how well a link fits this page: 2 = path and its query, 1 = the path alone, 0 = not this page
  const fit = (p) => {
    if (!p) return 0;
    const [path, q] = p.split("?");
    if (path !== here) return 0;
    if (!q) return 1;
    return [...new URLSearchParams(q)].every(([k, v]) => query.get(k) === v) ? 2 : 0;
  };
  fetch("/api/menu").then((r) => r.json()).then(({ sections, top: extra, moved, folded }) => {
    window.STRATMAX_MOVED = moved || {};
    window.STRATMAX_FOLDED = folded || {};
    window.STRATMAX_MENU = sections;
    const before = (extra && extra.before) || [];
    // the section of this page: its own address (/players), or one of its options' pages (/team, /replay, /maps)
    let cur = sections.find((s) => here === `/${s.id}`);
    if (!cur) cur = sections.find((s) => s.options.some((o) => o.page && pathOf(o.page) === here && !o.page.startsWith("/ask")));
    const tabs = [
      ...before.map((t) => ({ href: t.page, title: t.title, icon: t.icon, on: !cur && pathOf(t.page) === here })),
      ...sections.map((s) => ({ href: s.page || `/${s.id}`, title: s.title, icon: s.icon, on: s === cur })),
    ];
    top.querySelector(".tabs-top").innerHTML = tabs.map((t) =>
      `<a role="tab" href="${esc(t.href)}" title="${esc(t.title)}"${t.on ? ' class="on" aria-selected="true"' : ""}>${ic(t.icon)}<span>${esc(t.title)}</span></a>`).join("");
    if (cur) {
      const shown = cur.options.filter((o) => !o.hidden && !o.soon);
      // the sub-tab you are on: ?o= on a section page, else the best-fitting page (/maps?mode=search over /maps)
      let on = here === `/${cur.id}` && opt ? shown.find((o) => o.id === opt) : null;
      if (!on && !(here === `/${cur.id}` && opt)) {
        const best = Math.max(0, ...shown.map((o) => fit(o.page)));
        on = best ? shown.find((o) => fit(o.page) === best) : null;
      }
      sub.querySelector(".tabs-sub").innerHTML = shown.map((o) => {
        const href = o.page || `/${cur.id}?o=${o.id}`;
        return `<a href="${esc(href)}" title="${esc(o.about || o.label)}"${o === on ? ' class="on" aria-current="page"' : ""}>${ic(o.icon)}<span>${esc(o.label)}</span></a>`;
      }).join("");
    } else {
      sub.classList.add("empty");
    }
    document.dispatchEvent(new CustomEvent("stratmax-menu", { detail: sections }));
  }).catch(() => { sub.querySelector(".tabs-sub").innerHTML = '<span class="muted">The menu could not load.</span>'; });

  // Every table on every page: a column's heading takes the alignment of its cells (numbers sit right, so their
  // heading does too), and an empty heading over confidence labels says "Confidence". Pages build tables at any
  // time, so this runs after each change (D-139).
  const NUMERIC = /^[-+−]?[\d.,]+\s*(%|s|k)?$|^\d+\s*[-/]\s*\d+$/;
  function alignTable(t) {
    const rows = [...t.rows];
    const head = rows.find((r) => r.querySelector("th"));
    if (!head || head.cells.length < 2) return;
    const body = rows.filter((r) => r !== head && r.querySelector("td"));
    if (!body.length) return;
    [...head.cells].forEach((th, i) => {
      if (th.colSpan > 1 || th.dataset.aligned) return;
      const cells = body.map((r) => r.cells[i]).filter((c) => c && c.colSpan === 1 && c.textContent.trim());
      if (!cells.length) return;
      const right = cells.filter((c) => c.classList.contains("num") || getComputedStyle(c).textAlign === "right"
        || NUMERIC.test(c.textContent.trim())).length;
      if (right * 2 > cells.length) {
        th.style.textAlign = "right";
        cells.forEach((c) => { if (NUMERIC.test(c.textContent.trim())) c.style.textAlign = "right"; });
      }
      if (!th.textContent.trim() && cells.filter((c) => c.querySelector(".conf")).length * 2 > cells.length) th.textContent = "Confidence";
      th.dataset.aligned = "1";
    });
  }
  // An icon in front of each card's title (D-153), picked by the title's words; the first rule that fits wins.
  const CARD_ICONS = [
    [/next match|veto|prep/i, "calendar"], [/newest match|latest official|match report|match history/i, "match"],
    [/attention|warning|problem/i, "alert"], [/next step|setup step|^\d\. /i, "steps"], [/inbox|import/i, "inbox"],
    [/form|performance|trend|rating/i, "stats"], [/missing|download|want/i, "download"], [/stored|demos|copies/i, "library"],
    [/storage|purge/i, "storage"], [/division|preset/i, "divisions"], [/map/i, "map"], [/econom|buy/i, "economy"],
    [/player|roster|roles/i, "roster"], [/opening|trade|duel/i, "skills"], [/plays|strat/i, "board"],
    [/round|side/i, "replay"], [/more about|team/i, "teams"], [/refresh|check/i, "checks"], [/history|last /i, "history"],
  ];
  function cardIcon(h) {
    if (h.dataset.ic || !window.SMIcon) return;
    h.dataset.ic = "1";
    const text = h.textContent.trim(), hit = CARD_ICONS.find(([re]) => re.test(text));
    if (hit) h.insertAdjacentHTML("afterbegin", window.SMIcon(hit[1], "ic card-ic"));
  }
  let queued = false;
  const alignAll = () => {
    queued = false;
    document.querySelectorAll("table").forEach(alignTable);
    document.querySelectorAll(".card > h2:not([data-ic]), .card > .mrhead h2:not([data-ic])").forEach(cardIcon);
  };
  new MutationObserver(() => { if (!queued) { queued = true; requestAnimationFrame(alignAll); } })
    .observe(document.documentElement, { childList: true, subtree: true });
})();
