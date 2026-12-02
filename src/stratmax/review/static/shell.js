// The StratMax app's menu (Phase 12b, D-111): on every page, a left menu with Overview and the five categories of the
// console menu. Docked on the Overview and category pages; a drawer (the button left of the name) on the tool pages.
"use strict";
(() => {
  const docked = document.body.dataset.shell === "docked";
  const header = document.querySelector("header");
  const name = header && header.querySelector("strong");
  if (name) {
    const btn = document.createElement("button");
    btn.id = "navbtn"; btn.title = "Menu"; btn.setAttribute("aria-label", "Menu"); btn.textContent = "☰";
    const brand = document.createElement("a");
    brand.className = "brand"; brand.href = "/"; brand.title = "Overview";
    brand.innerHTML = '<img src="/static/stratmax.png" alt="">StratMax';
    name.replaceWith(btn, brand);
    btn.onclick = () => { if (docked) document.body.classList.toggle("docked"); else document.body.classList.toggle("navopen"); };
  }
  const nav = document.createElement("nav");
  nav.id = "appnav"; nav.setAttribute("aria-label", "StratMax menu");
  document.body.appendChild(nav);
  if (docked) document.body.classList.add("docked");
  document.addEventListener("click", (e) => {
    if (!docked && document.body.classList.contains("navopen") && !nav.contains(e.target) && e.target.id !== "navbtn") {
      document.body.classList.remove("navopen");
    }
  });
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
  const here = location.pathname, opt = new URLSearchParams(location.search).get("o");
  fetch("/api/menu").then((r) => r.json()).then(({ sections }) => {
    window.STRATMAX_MENU = sections;
    let h = `<a class="sec${here === "/" ? " on" : ""}" href="/">Overview</a>`;
    sections.forEach((s, i) => {
      const on = here === `/${s.id}` || s.options.some((o) => o.page === here);
      h += `<a class="sec${on && !opt ? " on" : ""}" href="/${s.id}">${i + 1}. ${esc(s.title)}</a>`;
      if (on) {
        s.options.forEach((o, j) => {
          const href = o.page && !o.tools.length ? o.page : `/${s.id}?o=${o.id}`;
          const cur = (on && opt === o.id) || (o.page && here === o.page);
          h += `<a class="opt${cur ? " on" : ""}${o.soon ? " soon" : ""}" href="${href}">${i + 1}.${j + 1} ${esc(o.label)}</a>`;
        });
      }
    });
    nav.innerHTML = h;
    document.dispatchEvent(new CustomEvent("stratmax-menu", { detail: sections }));
  }).catch(() => { nav.innerHTML = '<p class="muted" style="padding:8px 14px">The menu could not load.</p>'; });
})();
