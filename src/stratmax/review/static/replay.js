// Reworked replay (Phase 12e, D-113): player cards on both sides, one toolbar with panels, timeline ticks for the
// drawings, the help box. Runs after review.js and coach.js and uses their state and functions.
"use strict";
(() => {
  const SHIELD = '<svg viewBox="0 0 16 16" aria-label="armor"><title>armor</title><path d="M8 1 2 3.5v4C2 11 4.6 14 8 15c3.4-1 6-4 6-7.5v-4z" fill="currentColor"/></svg>';
  const HELMET = '<svg viewBox="0 0 16 16" aria-label="helmet"><title>helmet</title><path d="M2 11c0-4 2.7-7 6-7s6 3 6 7v1H2z" fill="currentColor"/></svg>';
  const KIT = '<svg viewBox="0 0 16 16" aria-label="defuse kit"><title>defuse kit</title><rect x="2" y="5" width="12" height="8" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M5 9h6M8 6.5v5" stroke="currentColor" stroke-width="1.6"/></svg>';

  // --- player cards ---------------------------------------------------------------------------------------------------
  function kdaNow(sid, name, tick) {
    const r = state.round, base = (r.kda_before || {})[sid] || [0, 0, 0];
    let [k, d, a] = base;
    for (const x of r.kills) {
      if (x.tick > tick) break;
      if (x.attacker === name && x.victim !== name && sideName(x.attacker_side) !== sideName(x.victim_side)) k += 1;
      if (x.victim === name) d += 1;
      if (x.assister === name) a += 1;
    }
    return [k, d, a];
  }

  window.renderCards = function (rows, tick) {
    const r = state.round;
    for (const key of ["A", "B"]) {
      const mine = rows.filter((x) => x.p.key === key).sort((x, y) => String(x.p.name).localeCompare(String(y.p.name)));
      $(`cards${key}`).innerHTML = mine.map(({ sid, p, hp, alive, armor, money }) => {
        const lo = at(r.loadouts[sid], tick), helmet = lo && lo[2], kit = lo && lo[3];
        const [k, d, a] = kdaNow(sid, p.name, tick);
        const bomb = alive && carries(sid, tick);
        const blind = alive && r.blinds.find((b) => b.victim === sid && tick >= b.tick && tick <= b.to);
        const hpc = hp <= 20 ? " crit" : hp <= 50 ? " low" : "";
        return `<div class="pcard ${esc(p.side)}${alive ? "" : " dead"}${bomb ? " bomb" : ""}${state.focus === sid ? " focus" : ""}" data-sid="${esc(sid)}" title="Click to pick ${esc(p.name)} out on the map">` +
          `<div class="row1"><span class="pname ${esc(p.side)}">${esc(p.name)}</span>${bomb ? '<span class="c4tag" title="carrying the bomb">C4</span>' : ""}` +
          `<span class="kda" title="kills / deaths / assists in the match so far">${k} / ${d} / ${a}</span></div>` +
          `<div class="hpbar${hpc}"><span style="width:${alive ? hp : 0}%"></span></div>` +
          `<div class="row2"><span>${alive ? hp : "dead"}</span><span class="gearico">${armor > 0 ? SHIELD + armor : ""}${helmet && armor > 0 ? HELMET : ""}${kit ? KIT : ""}</span>` +
          `${blind ? '<span class="flashed">flashed</span>' : ""}<span class="money">${money == null ? "" : "$" + money.toLocaleString("en-US")}</span></div>` +
          (alive ? loadoutHtml(sid, tick, 0) : "") + "</div>";
      }).join("");
      for (const c of $(`cards${key}`).children) {
        c.onclick = () => { state.focus = state.focus === c.dataset.sid ? null : c.dataset.sid; state.shown = null; draw(); };
      }
    }
    if (!Object.keys(r.loadouts).length) {
      $("cardsA").insertAdjacentHTML("beforeend", '<p class="muted small">Loadouts are not stored for this match yet: run <code>stratmax add-loadouts</code>.</p>');
    }
  };

  // --- toolbar and panels ---------------------------------------------------------------------------------------------
  const TITLES = { events: "Kill feed and bomb", mistakes: "Flagged moments", draw: "Draw on the map", playlist: "Playlist", clip: "Clip (GIF)", playbook: "Playbook" };
  function openPanel(name) {
    const panel = $("panel"), same = !panel.hidden && panel.dataset.p === name;
    document.querySelectorAll("#toolbar button").forEach((b) => b.classList.toggle("on", !same && b.dataset.panel === name));
    if (same) { closePanel(); return; }
    panel.hidden = false; panel.dataset.p = name;
    $("ptitle").textContent = TITLES[name];
    panel.querySelectorAll(".pbody > div").forEach((d) => d.classList.toggle("on", d.dataset.p === name));
  }
  function closePanel() {
    $("panel").hidden = true; $("panel").dataset.p = "";
    document.querySelectorAll("#toolbar button").forEach((b) => b.classList.remove("on"));
  }
  document.querySelectorAll("#toolbar button").forEach((b) => (b.onclick = () => openPanel(b.dataset.panel)));
  $("pclose").onclick = closePanel;

  // counts on the toolbar, and the drawings as bars on the timeline
  function badges() {
    const r = state.round;
    if (!r) return;
    $("nflag").textContent = r.mistakes.length ? `(${r.mistakes.length})` : "";
    const ds = (typeof coach !== "undefined" && coach.drawings) || [];
    $("ndraw").textContent = ds.length ? `(${ds.length})` : "";
    drawMarks(ds.map((d) => ({
      from: d.from_tick ?? r.ticks.start, to: d.to_tick ?? r.ticks.last,
      text: `drawing: ${d.title || "untitled"} (${d.shapes.length} shapes)`,
    })));
  }
  const prevRound = window.coachRound;
  window.coachRound = async function (r) {
    state.focus = null;
    if (prevRound) await prevRound(r);
    badges();
  };
  new MutationObserver(badges).observe($("drawings"), { childList: true });

  // --- zoom: fit the map's drawn part, wheel to zoom, right-drag to pan, 0 to fit again ---------------------------------
  const fitCache = {};
  function fitBox(img) {  // the part of the radar picture that has the map in it (the rest is empty)
    if (!img) return { x: 0, y: 0, size: 1024 };
    if (fitCache[img.src]) return fitCache[img.src];
    const c = document.createElement("canvas"); c.width = c.height = 256;
    const g = c.getContext("2d"); g.drawImage(img, 0, 0, 256, 256);
    const d = g.getImageData(0, 0, 256, 256).data;
    let x0 = 256, y0 = 256, x1 = 0, y1 = 0;
    for (let y = 0; y < 256; y++) for (let x = 0; x < 256; x++) {
      const i = (y * 256 + x) * 4;
      if (d[i + 3] > 20 && d[i] + d[i + 1] + d[i + 2] > 40) { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); }
    }
    if (x1 <= x0) return (fitCache[img.src] = { x: 0, y: 0, size: 1024 });
    const pad = 6, size = Math.min(1024, (Math.max(x1 - x0, y1 - y0) + 2 * pad) * 4);
    const cx = ((x0 + x1) / 2) * 4, cy = ((y0 + y1) / 2) * 4;
    return (fitCache[img.src] = clampView({ x: cx - size / 2, y: cy - size / 2, size }));
  }
  function clampView(v) {
    v.size = Math.max(160, Math.min(1024, v.size));
    v.x = Math.max(-v.size * 0.25, Math.min(1024 - v.size * 0.75, v.x));
    v.y = Math.max(-v.size * 0.25, Math.min(1024 - v.size * 0.75, v.y));
    return v;
  }
  function fit() {
    const img = state.level === "lower" && state.img.lower ? state.img.lower : state.img.upper;
    state.view = { ...fitBox(img) };
    if (state.round) draw();
  }
  function screenToRadar(e) {
    const r = canvas.getBoundingClientRect(), side = Math.min(r.width, r.height);
    const left = r.left + (r.width - side) / 2, top = r.top + (r.height - side) / 2, v = state.view;
    return [v.x + ((e.clientX - left) * v.size) / side, v.y + ((e.clientY - top) * v.size) / side, side];
  }
  canvas.addEventListener("wheel", (e) => {
    if (!state.view) return;
    e.preventDefault();
    const [mx, my] = screenToRadar(e), v = state.view, f = e.deltaY > 0 ? 1.15 : 1 / 1.15;
    const size = Math.max(160, Math.min(1024, v.size * f));
    state.view = clampView({ size, x: mx - ((mx - v.x) * size) / v.size, y: my - ((my - v.y) * size) / v.size });
    draw();
  }, { passive: false });
  let pan = null;
  canvas.addEventListener("contextmenu", (e) => e.preventDefault());
  canvas.addEventListener("mousedown", (e) => {
    if (e.button !== 2 || !state.view) return;
    const r = canvas.getBoundingClientRect();
    pan = { x: e.clientX, y: e.clientY, v: { ...state.view }, side: Math.min(r.width, r.height) };
  });
  window.addEventListener("mousemove", (e) => {
    if (!pan) return;
    const k = pan.v.size / pan.side;
    state.view = clampView({ size: pan.v.size, x: pan.v.x - (e.clientX - pan.x) * k, y: pan.v.y - (e.clientY - pan.y) * k });
    draw();
  });
  window.addEventListener("mouseup", () => { pan = null; });
  let fittedMap = null;
  const prevOpen = window.coachRound;
  window.coachRound = async function (r) {
    if (fittedMap !== r.map) { fittedMap = r.map; fit(); }
    if (prevOpen) await prevOpen(r);
  };
  document.querySelectorAll("#levelbox button").forEach((b) => b.addEventListener("click", () => setTimeout(fit, 0)));

  // --- help -------------------------------------------------------------------------------------------------------------
  const SEEN = "stratmax.replay.help.seen";
  function help(show) { $("help").hidden = !show; if (show) $("helpok").focus(); }
  $("helpbtn").onclick = () => help(true);
  $("helpok").onclick = () => { if ($("helpseen").checked) localStorage.setItem(SEEN, "1"); help(false); };
  $("help").addEventListener("click", (e) => { if (e.target.id === "help") help(false); });
  if (!localStorage.getItem(SEEN)) help(true);

  document.addEventListener("keydown", (e) => {
    if (e.target.matches("input:not([type=range]):not([type=checkbox]), textarea, select")) return;
    if (e.key === "?") { help($("help").hidden); return; }
    if (e.key === "0") { fit(); return; }
    if (e.key === "Escape") {
      if (!$("help").hidden) help(false);
      else if (!$("panel").hidden && !(typeof coach !== "undefined" && (coach.tool || coach.draft))) closePanel();
    }
  });
})();
