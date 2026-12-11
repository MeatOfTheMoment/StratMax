// StratMax heatmaps and round overlay (Phase 9c, D-105). Read-only views of stored data.
"use strict";

const $ = (id) => document.getElementById(id);
const canvas = $("map"), ctx = canvas.getContext("2d");
const SIZE = 1024;
const state = {
  mode: "heatmap", level: "upper", map: null, mapInfo: null, img: { upper: null, lower: null },
  heat: null, ov: null, t: 0, playing: false, hot: null, hidden: new Set(), hits: [],
};

async function api(path) {
  const r = await fetch(path);
  const body = await r.json();
  if (!r.ok) throw new Error(body.error || r.statusText);
  return body;
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
function loadImage(src) {
  return new Promise((ok, fail) => { const i = new Image(); i.onload = () => ok(i); i.onerror = fail; i.src = src; });
}
const words = (s) => String(s ?? "").replaceAll("_", " ");
const replayUrl = (mid, round, s) =>
  `/replay?match=${encodeURIComponent(mid)}&round=${round}&t=${Math.max(0, Math.round(s ?? 0))}`;

// --- filters ----------------------------------------------------------------------------------------------------------
function fill(sel, items, keepFirst = true) {
  const first = keepFirst ? sel.querySelector("option") : null;
  sel.innerHTML = (first ? first.outerHTML : "") + items.map(([v, label]) => `<option value="${esc(v)}">${esc(label)}</option>`).join("");
}

async function loadOptions(map) {
  const o = await api(`/api/views/options${map ? "?map=" + encodeURIComponent(map) : ""}`);
  if (!map) {
    fill($("f-map"), o.maps.map((m) => [m.map, `${m.map.replace("de_", "")} (${m.matches})`]), false);
    fill($("f-buy"), o.buys.map((b) => [b, words(b)]));
    fill($("f-their_buy"), o.buys.map((b) => [b, words(b)]));
    fill($("f-score"), Object.entries(o.scores).map(([k, v]) => [k, k === "any" ? "any" : `${words(k)}: ${v}`]), false);
    fill($("f-scope"), o.scopes.map((s) => [s, s === "default" ? "default (no benchmarks)" : s === "all" ? "all (with benchmarks)" : s]), false);
    fill($("f-match_type"), o.match_types.map((t) => [t, t]));
    fill($("f-kind"), Object.entries(o.kinds).map(([k, v]) => [k, `${k}: ${v}`]), false);
    fill($("f-align"), Object.entries(o.aligns).map(([k, v]) => [k, v]), false);
    $("f-team").placeholder = o.my_team ? `my team (${o.my_team})` : "team name as in the demo";
    $("pltypes").innerHTML = Object.entries(o.mistake_types).map(([k, v]) =>
      `<label title="${esc(v)}"><input type="checkbox" value="${esc(k)}"> ${esc(words(k))}</label>`).join("");
  } else {
    $("teamlist").innerHTML = (o.my_team ? [`my team`] : []).concat(o.teams).map((t) => `<option value="${esc(t)}">`).join("");
    $("playerlist").innerHTML = o.players.map((p) => `<option value="${esc(p)}">`).join("");
  }
}

function params() {
  const fd = new FormData($("form"));
  const p = new URLSearchParams();
  const who = fd.get("who");
  const gtypes = [];
  for (const [k, v] of fd.entries()) {
    if (k === "gtype") { gtypes.push(v); continue; }
    if (state.mode !== "utility" && (k === "u_from" || k === "u_to")) continue;
    if (state.mode === "utility" && ["kind", "from_s", "to_s", "align", "max_rounds"].includes(k)) continue;
    if (k === "who" || v === "" || v == null) continue;
    if ((k === "team" && who !== "team") || (k === "player" && who !== "player")) continue;
    if (state.mode === "heatmap" && (k === "align" || k === "max_rounds")) continue;
    if (state.mode === "overlay" && (k === "kind" || k === "from_s" || k === "to_s")) continue;
    if (state.mode === "search" && ["kind", "from_s", "to_s", "align", "max_rounds"].includes(k)) continue;
    if (k.startsWith("s_")) continue;  // the situation's own fields go in the sketch
    p.set(k, v);
  }
  if (state.mode === "utility") p.set("types", gtypes.length ? gtypes.join(",") : "none");
  return p;
}

function restore() {  // from the address bar, so a view can be bookmarked or sent from the replay
  const q = new URLSearchParams(location.search);
  if (q.get("mode")) setMode(q.get("mode"), false);
  const form = $("form");
  for (const [k, v] of q.entries()) {
    const el = form.elements[k];
    if (!el || k === "who" || k === "gtype") continue;
    el.value = v;
  }
  if (q.get("types")) {
    const on = q.get("types").split(",");
    form.querySelectorAll("input[name=gtype]").forEach((c) => { c.checked = on.includes(c.value); });
  }
  const who = q.get("player") ? "player" : "team";
  form.querySelector(`input[name=who][value=${who}]`).checked = true;
  showWho();
  return q.has("map");
}

function showWho() {
  const who = new FormData($("form")).get("who");
  $("teambox").hidden = who !== "team";
  $("playerbox").hidden = who !== "player";
}

function setMode(mode, run = true) {
  state.mode = mode;
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
  const subTab = mode === "search" ? "/maps?mode=search" : "/maps";  // the Maps tab's sub-tabs follow the mode (D-153)
  document.querySelectorAll(".tabs-sub a").forEach((a) => a.classList.toggle("on", a.getAttribute("href") === subTab));
  document.querySelectorAll("[data-for]").forEach((el) => { el.hidden = el.dataset.for !== mode; });
  stop();
  if (run && $("f-map").value) show();
  else draw();
}

async function setMap(map) {
  if (state.map === map) return;
  state.map = map;
  state.mapInfo = await api(`/api/map/${map}`);
  state.img.upper = await loadImage(`/api/radar/${map}`);
  state.img.lower = state.mapInfo.has_lower ? await loadImage(`/api/radar/${map}?lower=1`) : null;
  $("levelbox").hidden = !state.mapInfo.has_lower;
  if (!state.mapInfo.has_lower) setLevel("upper");
  await loadOptions(map);
}

async function show() {
  const p = params();
  if (!p.get("map")) return;
  await setMap(p.get("map"));
  draw();
  const q = new URLSearchParams(p); q.set("mode", state.mode);
  history.replaceState(null, "", "/maps?" + q.toString());
  $("status").textContent = "Loading...";
  stop();
  // Only the newest Show counts: an answer that arrives after a later Show (another player, another map) is dropped,
  // so a slow earlier answer can't paint over the newer one.
  const seq = (state.showSeq = (state.showSeq || 0) + 1);
  const mode = state.mode;
  try {
    let res;
    if (mode === "heatmap") res = await api("/api/views/heatmap?" + p.toString());
    else if (mode === "search") res = await postJson("/api/views/search", { filters: Object.fromEntries(p.entries()), sketch: sketchArgs() });
    else if (mode === "utility") {
      if (p.get("types") === "none") throw new Error("Tick at least one grenade type.");
      res = await api("/api/views/utility?" + p.toString());
    } else res = await api("/api/views/overlay?" + p.toString());
    if (seq !== state.showSeq || mode !== state.mode) return;
    if (mode === "heatmap") {
      state.heat = res;
      state.heatImg = {};
      state.heatTop = null;
      showHeatInfo();
    } else if (mode === "search") {
      state.found = res;
      showSearchInfo();
    } else if (mode === "utility") {
      state.util = res;
      state.ugroup = null;
      showUtilInfo();
    } else {
      state.ov = res;
      state.hidden = new Set();
      state.hot = null;
      showOverlayInfo();
    }
    $("status").textContent = "";
  } catch (e) {
    if (seq !== state.showSeq) return;
    $("status").textContent = e.message;
    $("sample").textContent = e.message;
    $("notes").innerHTML = "";
    if (state.mode === "heatmap") state.heat = null; else if (state.mode === "utility") state.util = null; else state.ov = null;
  }
  draw();
}

function sampleLine(s, extra = "") {
  return `<b>${s.rounds}</b> rounds from <b>${s.matches}</b> matches, confidence <b>${esc(s.confidence)}</b>` + extra;
}
function showNotes(notes) { $("notes").innerHTML = (notes || []).map((n) => `<li>${esc(n)}</li>`).join(""); }

// --- heatmap ----------------------------------------------------------------------------------------------------------
function showHeatInfo() {
  const h = state.heat;
  const pts = h.unit === "seconds" ? `${h.sample.points} position samples` : `${h.sample.points} ${h.unit}`;
  $("sample").innerHTML = `<div><b>${esc(h.who.name)}</b>: ${esc(h.kind_means)}.</div>` +
    sampleLine(h.sample, `; ${pts} (${esc(h.sample.points_confidence)}).`);
  showNotes(h.notes);
  $("mlist").innerHTML = h.matches.map((m) =>
    `<li data-mid="${esc(m.match_id)}">${esc((m.played_at || "").slice(0, 10))} ${esc(m.teams)} <span class="muted">${m.rounds} rounds</span></li>`).join("");
  for (const li of $("mlist").children) li.onclick = () => window.open(`/replay?match=${encodeURIComponent(li.dataset.mid)}`, "_blank");
  const per = h.peak_per_round;
  $("scale").textContent = h.unit === "seconds"
    ? `brightest cell: ${per?.toFixed(2)} s per round (cell ${h.cell_units} units)`
    : `brightest cell: ${h.peak} ${h.unit} in ${h.sample.rounds} rounds (cell ${h.cell_units} units)`;
}

// Inferno-like colours (dark purple to pale yellow), readable for most kinds of colour blindness.
const STOPS = [[0, [20, 11, 52]], [0.25, [87, 16, 110]], [0.5, [188, 55, 84]], [0.75, [249, 142, 9]], [1, [252, 255, 164]]];
function colour(v) {
  for (let i = 1; i < STOPS.length; i++) {
    if (v <= STOPS[i][0]) {
      const [a, ca] = STOPS[i - 1], [b, cb] = STOPS[i], f = (v - a) / (b - a);
      return ca.map((c, k) => Math.round(c + (cb[k] - c) * f));
    }
  }
  return STOPS[STOPS.length - 1][1];
}

function blur(src, n, sigma) {
  if (sigma <= 0) return src;
  const r = Math.ceil(sigma * 3), k = [];
  let sum = 0;
  for (let i = -r; i <= r; i++) { const w = Math.exp(-(i * i) / (2 * sigma * sigma)); k.push(w); sum += w; }
  for (let i = 0; i < k.length; i++) k[i] /= sum;
  const tmp = new Float32Array(n * n), out = new Float32Array(n * n);
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
    let s = 0;
    for (let i = -r; i <= r; i++) { const xx = x + i; if (xx >= 0 && xx < n) s += src[y * n + xx] * k[i + r]; }
    tmp[y * n + x] = s;
  }
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
    let s = 0;
    for (let i = -r; i <= r; i++) { const yy = y + i; if (yy >= 0 && yy < n) s += tmp[yy * n + x] * k[i + r]; }
    out[y * n + x] = s;
  }
  return out;
}

function heatImage(level) {
  const h = state.heat, n = SIZE / h.cell_px;
  const smooth = Number($("smooth").value), gain = Number($("gain").value);
  const key = `${level}|${smooth}|${gain}`;
  if (state.heatImg[key]) return state.heatImg[key];
  let grid = new Float32Array(n * n);
  for (const [cx, cy, v] of h.cells[level] || []) grid[cy * n + cx] += v;
  grid = blur(grid, n, smooth);
  // Scale on the 99th percentile of the lit cells (both floors), so one very busy cell doesn't hide the rest.
  if (state.heatTop == null || state.heatTopKey !== smooth) {
    const all = [];
    for (const lv of ["upper", "lower"]) {
      let g = new Float32Array(n * n);
      for (const [cx, cy, v] of h.cells[lv] || []) g[cy * n + cx] += v;
      g = blur(g, n, smooth);
      for (const v of g) if (v > 1e-6) all.push(v);
    }
    all.sort((a, b) => a - b);
    state.heatTop = all.length ? all[Math.min(all.length - 1, Math.floor(all.length * 0.99))] : 1;
    state.heatTopKey = smooth;
  }
  const off = document.createElement("canvas");
  off.width = off.height = n;
  const oc = off.getContext("2d"), img = oc.createImageData(n, n);
  for (let i = 0; i < n * n; i++) {
    const v = Math.min(1, (grid[i] / state.heatTop) * gain);
    if (v < 0.02) continue;
    const [r, g, b] = colour(v);
    img.data[i * 4] = r; img.data[i * 4 + 1] = g; img.data[i * 4 + 2] = b;
    img.data[i * 4 + 3] = Math.round(255 * Math.min(0.92, 0.25 + v * 0.75));
  }
  oc.putImageData(img, 0, 0);
  state.heatImg[key] = off;
  return off;
}

function drawHeat() {
  const h = state.heat;
  if (!h) return;
  ctx.imageSmoothingEnabled = true;
  ctx.drawImage(heatImage(state.level), 0, 0, SIZE, SIZE);
  state.hits = [];
  if ($("dots").checked && h.points.length) {
    const own = h.kind === "kills";
    for (const p of h.points) {
      if (p[2] !== state.level) continue;
      ctx.beginPath();
      ctx.arc(p[0], p[1], 3.2, 0, Math.PI * 2);
      ctx.fillStyle = own ? "rgba(255,255,255,.9)" : "rgba(20,20,20,.9)";
      ctx.strokeStyle = own ? "rgba(0,0,0,.8)" : "rgba(255,255,255,.85)";
      ctx.lineWidth = 1.2;
      ctx.fill(); ctx.stroke();
      state.hits.push({ x: p[0], y: p[1], p });
    }
  }
}

function heatTip(hit) {
  const [, , , mid, round, , s, attacker, victim, weapon] = hit.p;
  const m = state.heat.matches.find((x) => x.match_id === mid);
  return `<b>${esc(attacker)}</b> ${esc(weapon)} <b>${esc(victim)}</b><br>round ${round}, ${s} s after freeze end<br>` +
    `<span class="muted">${esc(m ? m.teams : mid)} (${esc(m ? (m.played_at || "").slice(0, 10) : "")}); click: replay</span>`;
}

// --- overlay ----------------------------------------------------------------------------------------------------------
function roundColour(i, ours, alpha = 1) {
  // ours: blues and cyans, theirs: reds and oranges; each round a different shade so rounds can be told apart
  const hue = ours ? 175 + ((i * 37) % 70) : ((i * 29) % 45);
  const light = 52 + ((i * 13) % 22);
  return `hsla(${hue}, 85%, ${light}%, ${alpha})`;
}

function showOverlayInfo() {
  const o = state.ov;
  $("sample").innerHTML = `<div><b>${esc(o.who.name)}</b>, ${esc(o.align_means)}.</div>` +
    `<b>${o.rounds.length}</b> rounds drawn from <b>${o.sample.matches}</b> matches (${o.sample.fitting_rounds} fit the filters` +
    `${o.sample.with_plant != null ? `, ${o.sample.with_plant} of them with a plant` : ""}), ` +
    `confidence <b>${esc(o.sample.confidence)}</b>; won ${o.won} of ${o.rounds.length}.`;
  showNotes(o.notes);
  $("rlist").innerHTML = o.rounds.map((r, i) =>
    `<li data-i="${i}"><input type="checkbox" checked aria-label="draw this round"><span class="sw" style="background:${roundColour(i, true)}"></span>` +
    `<span>${esc(r.played_at)} r${r.round} ${r.score[0]}-${r.score[1]} <span class="muted">${esc(r.side)}, ${esc(words(r.buy))} vs ${esc(words(r.their_buy))}</span>` +
    `<br><span class="muted">${esc(r.teams)}</span></span><span class="res ${r.won ? "won" : "lost"}">${r.won ? "W" : "L"}</span></li>`).join("");
  for (const li of $("rlist").children) {
    const i = Number(li.dataset.i), r = o.rounds[i];
    li.onmouseenter = () => { state.hot = i; draw(); };
    li.onmouseleave = () => { state.hot = null; draw(); };
    li.querySelector("input").onchange = (e) => {
      if (e.target.checked) state.hidden.delete(i); else state.hidden.add(i);
      li.classList.toggle("off", !e.target.checked);
      draw();
    };
    li.onclick = (e) => {
      if (e.target.tagName === "INPUT") return;
      window.open(replayUrl(r.match_id, r.round, state.t - r.freeze_end_s - 2), "_blank");
    };
  }
  const sl = $("slider");
  sl.min = o.range[0]; sl.max = o.range[1];
  state.t = o.align === "plant" ? Math.max(o.range[0], -20) : 0;
  sl.value = state.t;
}

function at(r, track, t) {  // position at time t, between the stored samples
  const ts = r.t;
  if (!ts.length || t < ts[0] || t > ts[ts.length - 1]) return null;
  let lo = 0, hi = ts.length - 1;
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (ts[mid] <= t) lo = mid; else hi = mid - 1; }
  const a = track[lo];
  if (!a) return null;
  const b = track[lo + 1];
  if (!b || lo + 1 >= ts.length) return a;
  const f = (t - ts[lo]) / (ts[lo + 1] - ts[lo]);
  return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];
}

function toPx(x, y) { const m = state.mapInfo; return [(x - m.pos_x) / m.scale, (m.pos_y - y) / m.scale]; }
function onLevel(z) {
  const m = state.mapInfo;
  if (m.lower_below == null) return true;
  return (state.level === "lower") === (z < m.lower_below);
}

function shape(x, y, ours, size) {
  ctx.beginPath();
  if (ours) ctx.arc(x, y, size, 0, Math.PI * 2);
  else ctx.rect(x - size * 0.9, y - size * 0.9, size * 1.8, size * 1.8);
}

function drawOverlay() {
  const o = state.ov;
  if (!o) return;
  const t = state.t, trails = $("trails").checked, theirs = $("theirs").checked;
  state.hits = [];
  o.rounds.forEach((r, i) => {
    if (state.hidden.has(i)) return;
    const dim = state.hot != null && state.hot !== i;
    const base = dim ? 0.12 : 0.8;
    // kills so far: a small cross where the player died
    for (const k of r.kills) {
      if (k.t > t || (!k.victim_ours && !theirs) || k.t < r.t[0]) continue;
      const [x, y] = toPx(k.x, k.y);
      ctx.strokeStyle = roundColour(i, k.victim_ours, (dim ? 0.1 : 0.55) * (onLevel(k.z) ? 1 : 0.4));
      ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(x - 4, y - 4); ctx.lineTo(x + 4, y + 4); ctx.moveTo(x + 4, y - 4); ctx.lineTo(x - 4, y + 4); ctx.stroke();
    }
    if (r.plant && t >= r.plant.t && t <= r.t[r.t.length - 1]) {
      const [x, y] = toPx(r.plant.x, r.plant.y);
      ctx.fillStyle = `rgba(255,43,43,${dim ? 0.15 : 0.7})`;
      ctx.fillRect(x - 4, y - 4, 8, 8);
    }
    for (const [sid, p] of Object.entries(r.players)) {
      if (!p.ours && !theirs) continue;
      const pos = at(r, p.track, t);
      if (trails) {
        ctx.beginPath();
        let started = false;
        for (let s = Math.max(r.t[0], t - 3); s <= t; s += o.every_s) {
          const q = at(r, p.track, s);
          if (!q) { started = false; continue; }
          const [x, y] = toPx(q[0], q[1]);
          if (started) ctx.lineTo(x, y); else { ctx.moveTo(x, y); started = true; }
        }
        if (pos) { const [x, y] = toPx(pos[0], pos[1]); if (started) ctx.lineTo(x, y); }
        ctx.strokeStyle = roundColour(i, p.ours, base * 0.45);
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }
      if (!pos) continue;
      const [x, y] = toPx(pos[0], pos[1]);
      const lv = onLevel(pos[2]) ? 1 : 0.35;
      shape(x, y, p.ours, p.focus ? 7 : 5);
      ctx.fillStyle = roundColour(i, p.ours, base * lv);
      ctx.fill();
      if (p.focus || state.hot === i) { ctx.strokeStyle = `rgba(255,255,255,${lv})`; ctx.lineWidth = 1.5; ctx.stroke(); }
      state.hits.push({ x, y, i, sid, p });
    }
  });
  const sl = $("slider");
  sl.value = t;
  const rel = o.align === "plant"
    ? (t < 0 ? `${(-t).toFixed(1)} s before the plant` : `${t.toFixed(1)} s after the plant`)
    : `${t.toFixed(1)} s after freeze end`;
  $("clock").textContent = rel;
}

function overlayTip(hit) {
  const r = state.ov.rounds[hit.i], p = hit.p;
  return `<b>${esc(p.name)}</b> (${p.ours ? esc(state.ov.who.name) : "opponent"})<br>` +
    `${esc(r.teams)}, round ${r.round}${r.cs2_round && r.cs2_round !== r.round ? ` (CS2 ${r.cs2_round})` : ""}, ` +
    `${r.score[0]}-${r.score[1]}, ${esc(r.side)}<br><span class="muted">${esc(words(r.buy))} vs ${esc(words(r.their_buy))}; ` +
    `${r.won ? "won" : "lost"}; ${esc(r.played_at)}; click: replay</span>`;
}

// --- situation search (12g, D-115) -------------------------------------------------------------------------------------
state.sketch = { ours: [], theirs: [], smokes: [], fires: [] };
state.mark = "ours";
const MARK = {
  ours: { label: "team player", colour: "#3cdce6" }, theirs: { label: "opponent", colour: "#ff6b6b" },
  smokes: { label: "smoke", colour: "#cfd6de" }, fires: { label: "molotov", colour: "#ff8a1f" },
};
const TOKEN = document.querySelector('meta[name="stratmax-token"]').content;
async function postJson(path, body) {
  const r = await fetch(path, { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": TOKEN }, body: JSON.stringify(body) });
  const out = await r.json();
  if (!r.ok) throw new Error(out.error || r.statusText);
  return out;
}
const fval = (n) => { const el = $("form").elements[n]; return el && el.value !== "" ? Number(el.value) : null; };
function sketchArgs() {
  const f = $("form").elements;
  return {
    ...state.sketch, tolerance: fval("s_tolerance") || 300, phase: f.s_phase.value, from_s: fval("s_from"), to_s: fval("s_to"),
    site: f.s_site.value || null, alive_ours: [fval("s_ao_min") ?? 0, fval("s_ao_max") ?? 5], alive_theirs: [fval("s_at_min") ?? 0, fval("s_at_max") ?? 5],
  };
}
function toGame(px, py) { const m = state.mapInfo; return [px * m.scale + m.pos_x, m.pos_y - py * m.scale]; }
async function placeMark(pt) {
  if (!state.mapInfo) return;
  const list = state.sketch[state.mark], cap = state.mark === "ours" || state.mark === "theirs" ? 5 : 10;
  if (list.length >= cap) { $("status").textContent = `At most ${cap} ${MARK[state.mark].label} markers.`; return; }
  const [x, y] = toGame(pt.x, pt.y);
  let z = null;
  try { z = (await postJson(`/api/playbook/${state.map}/heights`, { points: [[x, y, state.level]] })).z[0]; } catch { /* no height: ignored */ }
  list.push([Math.round(x), Math.round(y), z]);
  draw();
}
canvas.addEventListener("contextmenu", (e) => {
  if (state.mode !== "search") return;
  e.preventDefault();
  const hit = nearest(canvasPoint(e));
  if (hit && hit.mark) { state.sketch[hit.mark].splice(hit.i, 1); draw(); }
});
document.querySelectorAll("#scontrols [data-mark]").forEach((b) => (b.onclick = () => {
  state.mark = b.dataset.mark;
  document.querySelectorAll("#scontrols [data-mark]").forEach((x) => x.classList.toggle("on", x === b));
}));
$("sclear").onclick = () => { state.sketch = { ours: [], theirs: [], smokes: [], fires: [] }; draw(); };

function drawSketch() {
  state.hits = [];
  if (!state.mapInfo) return;
  const tol = (fval("s_tolerance") || 300) / state.mapInfo.scale;
  for (const [kind, list] of Object.entries(state.sketch)) {
    list.forEach(([x, y, z], i) => {
      const [a, b] = toPx(x, y), m = MARK[kind], lv = z == null || onLevel(z) ? 1 : 0.35;
      ctx.globalAlpha = 0.5 * lv; ctx.setLineDash([6, 6]); ctx.strokeStyle = m.colour; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(a, b, tol, 0, 2 * Math.PI); ctx.stroke(); ctx.setLineDash([]);
      ctx.globalAlpha = lv; ctx.fillStyle = m.colour; ctx.strokeStyle = "#000";
      if (kind === "theirs") { ctx.beginPath(); ctx.rect(a - 9, b - 9, 18, 18); ctx.fill(); ctx.stroke(); }
      else { ctx.beginPath(); ctx.arc(a, b, 10, 0, 2 * Math.PI); ctx.fill(); ctx.stroke(); }
      ctx.fillStyle = "#111"; ctx.font = "bold 12px system-ui"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.fillText(kind === "smokes" ? "S" : kind === "fires" ? "M" : String(i + 1), a, b + 1);
      ctx.textAlign = "start"; ctx.textBaseline = "alphabetic"; ctx.globalAlpha = 1; ctx.lineWidth = 1;
      state.hits.push({ x: a, y: b, mark: kind, i, text: `${m.label} ${i + 1} (right-click to remove)` });
    });
  }
}

function showSearchInfo() {
  const o = state.found, s = o.stats;
  const ended = Object.entries(s.ended_by).map(([k, v]) => `${v} ${esc(words(k))}`).join(", ");
  $("sample").innerHTML = `<div><b>${esc(o.who.name)}</b>: found in <b>${s.rounds_found}</b> of ${s.rounds_checked} rounds` +
    `${s.share != null ? ` (${Math.round(s.share * 100)} %)` : ""}, confidence <b>${esc(s.confidence)}</b>.</div>` +
    (s.rounds_found ? `<div>Won <b>${s.won}</b> of them (${Math.round(s.win_rate * 100)} %). Ended by: ${ended}. ` +
      `Typically ${s.median_time_s} s after freeze end; the bomb was down in ${s.planted_at_moment}.</div>` : "");
  showNotes(o.notes);
  $("slist").innerHTML = o.rounds.map((r) => `<li data-m="${esc(r.match_id)}" data-r="${r.round}" data-t="${r.at_s}">` +
    `<span class="res ${r.won ? "won" : "lost"}">${r.won ? "W" : "L"}</span> ${esc(r.played_at)} r${r.round} vs ${esc(r.opponent)} ` +
    `<span class="muted">${r.at_s} s, ${esc(r.side)}, ${esc(words(r.buy))}; ${r.alive[0]}v${r.alive[1]}; off by ${r.mean_distance}</span></li>`).join("") ||
    '<li class="muted">No round looked like this. Try a wider "Within" or fewer markers.</li>';
  for (const li of $("slist").querySelectorAll("li[data-m]")) {
    li.onclick = () => window.open(replayUrl(li.dataset.m, li.dataset.r, Number(li.dataset.t) - 3), "_blank");
  }
}

// --- utility finder (Phase 14, D-143) ----------------------------------------------------------------------------------
// throw: [type, thrown px, py, level, landing px, py, level, match, round, s, thrower, won, group]
const GCOL = { smoke: "#d7dde4", molotov: "#ff8a1f", flashbang: "#ffe14d", he: "#e0457b" };
const GNAME = { smoke: "smoke", molotov: "molotov", flashbang: "flash", he: "HE" };
function groupOf(id) { return state.util.groups[id]; }
function showUtilInfo(keep = null) {
  const u = state.util, s = u.sample;
  const counts = Object.entries(u.types).filter(([, v]) => v.shown).map(([k, v]) => `${v.throws} ${esc(GNAME[k])}`).join(", ");
  $("sample").innerHTML = `<div><b>${esc(u.who.name)}</b>: <b>${u.throws.length}</b> throws (${counts}).</div>` + sampleLine(s, `; ${u.repeated} throws repeat.`);
  showNotes(u.notes);
  const rep = u.groups.filter((g) => g.count >= 2);
  $("uhead").textContent = `Throws that repeat (${rep.length})`;
  $("ulist").innerHTML = rep.slice(0, 80).map((g) => `<li data-g="${g.id}" class="${keep === g.id ? "on" : ""}"><span class="gk ${esc(g.type)}"></span>` +
    `<span><b>${g.count}x</b> ${esc(GNAME[g.type])} <span class="muted">~${g.median_s} s, ${esc(g.throwers.map((t) => t.name).slice(0, 2).join(", "))}</span></span>` +
    `<span class="res" title="Rounds won of the rounds it was thrown in (${esc(g.confidence)})">${g.win_pct ?? "-"} % <span class="muted">of ${g.rounds}</span></span></li>`).join("") ||
    '<li class="muted">No throw repeats with these filters.</li>';
  for (const li of $("ulist").querySelectorAll("li[data-g]")) li.onclick = () => pickGroup(Number(li.dataset.g));
  if (keep == null) { $("urhead").hidden = true; $("urounds").innerHTML = ""; }
}
function pickGroup(id) {
  const u = state.util;
  state.ugroup = state.ugroup === id ? null : id;
  for (const li of $("ulist").querySelectorAll("li[data-g]")) li.classList.toggle("on", Number(li.dataset.g) === state.ugroup);
  if (state.ugroup == null) { $("urhead").hidden = true; $("urounds").innerHTML = ""; draw(); return; }
  const g = groupOf(state.ugroup);
  const rows = u.throws.filter((t) => t[12] === state.ugroup);
  $("urhead").hidden = false;
  $("urhead").textContent = `${g.count}x ${GNAME[g.type]}: ${g.rounds} rounds, won ${g.won} (${g.win_pct ?? "-"} %, ${g.confidence})`;
  $("urounds").innerHTML = rows.map((t) => {
    const r = u.rounds[`${t[7]}:${t[8]}`] || {};
    return `<li data-m="${esc(t[7])}" data-r="${t[8]}" data-t="${t[9]}"><span class="res ${t[11] ? "won" : "lost"}" style="margin-left:0">${t[11] ? "W" : "L"}</span>` +
      `<span>${esc(r.played_at || "")} r${t[8]}${r.cs2_round && r.cs2_round !== t[8] ? ` (CS2 ${r.cs2_round})` : ""} vs ${esc(r.opponent || "?")} <span class="muted">${r.score ? r.score.join("-") : ""}, ${esc(r.side || "")}, ${t[9]} s, ${esc(t[10] || "")}</span></span></li>`;
  }).join("");
  for (const li of $("urounds").children) li.onclick = () => window.open(replayUrl(li.dataset.m, li.dataset.r, Number(li.dataset.t) - 2), "_blank");
  draw();
}
function marker(type, x, y, r) {
  ctx.beginPath();
  if (type === "smoke") ctx.arc(x, y, r, 0, Math.PI * 2);
  else if (type === "molotov") { ctx.moveTo(x, y - r * 1.2); ctx.lineTo(x + r * 1.1, y + r * 0.8); ctx.lineTo(x - r * 1.1, y + r * 0.8); ctx.closePath(); }
  else if (type === "flashbang") { ctx.moveTo(x, y - r * 1.2); ctx.lineTo(x + r * 1.2, y); ctx.lineTo(x, y + r * 1.2); ctx.lineTo(x - r * 1.2, y); ctx.closePath(); }
  else ctx.rect(x - r * 0.9, y - r * 0.9, r * 1.8, r * 1.8);
}
function drawUtil() {
  state.hits = [];
  const u = state.util;
  if (!u) return;
  const rep = $("u_rep").checked, lines = $("u_lines").checked, pick = state.ugroup;
  const lvl = (l) => (l === state.level ? 1 : 0.3);
  for (const t of u.throws) {
    const g = groupOf(t[12]);
    if (rep && g.count < 2) continue;
    if (pick != null && t[12] !== pick) continue;
    const a = Math.max(lvl(t[3]), lvl(t[6]));
    if (a < 1 && pick == null && !rep) continue;  // other floor: only when picked out
    const strong = pick != null || g.count >= 2;
    ctx.globalAlpha = (strong ? 0.75 : 0.3) * a;
    if (lines) {
      ctx.strokeStyle = GCOL[t[0]]; ctx.lineWidth = strong ? 1.4 : 0.8;
      ctx.beginPath(); ctx.moveTo(t[1], t[2]); ctx.lineTo(t[4], t[5]); ctx.stroke();
      ctx.fillStyle = GCOL[t[0]];
      ctx.beginPath(); ctx.arc(t[1], t[2], 1.8, 0, Math.PI * 2); ctx.fill();
    }
    ctx.globalAlpha = (strong ? 0.95 : 0.55) * lvl(t[6]);
    marker(t[0], t[4], t[5], strong ? 4.5 : 3);
    ctx.fillStyle = GCOL[t[0]]; ctx.fill();
    ctx.strokeStyle = "rgba(0,0,0,.8)"; ctx.lineWidth = 1; ctx.stroke();
    state.hits.push({ x: t[4], y: t[5], p: t });
  }
  ctx.globalAlpha = 1;
  if (pick == null) {  // the repeated throws' landings, with their count
    ctx.font = "bold 11px system-ui"; ctx.textAlign = "left"; ctx.textBaseline = "middle";
    for (const g of u.groups) {
      if (g.count < 5 || g.llevel !== state.level) continue;
      ctx.fillStyle = "rgba(0,0,0,.75)"; ctx.fillRect(g.lpx + 6, g.lpy - 7, ctx.measureText(`${g.count}x`).width + 6, 14);
      ctx.fillStyle = "#fff"; ctx.fillText(`${g.count}x`, g.lpx + 9, g.lpy);
    }
    ctx.textBaseline = "alphabetic";
  }
}
function utilTip(hit) {
  const t = hit.p, g = groupOf(t[12]), r = state.util.rounds[`${t[7]}:${t[8]}`] || {};
  return `<b>${esc(t[10] || "?")}</b> ${esc(GNAME[t[0]])}, ${t[9]} s after freeze end<br>round ${t[8]} vs ${esc(r.opponent || "?")} (${esc(r.played_at || "")}), ${t[11] ? "won" : "lost"}` +
    `<br><span class="muted">${g.count >= 2 ? `thrown like this ${g.count}x in ${g.rounds} rounds, won ${g.win_pct} %` : "thrown like this once"}; click: its rounds</span>`;
}

// --- drawing, playback, mouse ------------------------------------------------------------------------------------------
function draw() {
  ctx.clearRect(0, 0, SIZE, SIZE);
  const img = state.level === "lower" && state.img.lower ? state.img.lower : state.img.upper;
  if (img) ctx.drawImage(img, 0, 0, SIZE, SIZE);
  ctx.fillStyle = "rgba(8,9,12,.35)";  // dim the radar a little so the data stands out
  ctx.fillRect(0, 0, SIZE, SIZE);
  if (state.mode === "heatmap") drawHeat();
  else if (state.mode === "search") drawSketch();
  else if (state.mode === "utility") drawUtil();
  else drawOverlay();
}

let last = null;
function tick(now) {
  if (!state.playing) return;
  if (last != null) {
    state.t += ((now - last) / 1000) * Number($("speed").value);
    if (state.t >= state.ov.range[1]) { state.t = state.ov.range[1]; stop(); }
  }
  last = now;
  draw();
  if (state.playing) requestAnimationFrame(tick);
}
function play() {
  if (!state.ov) return;
  if (state.t >= state.ov.range[1]) state.t = state.ov.range[0];
  state.playing = true; last = null; $("play").textContent = "Pause";
  requestAnimationFrame(tick);
}
function stop() { state.playing = false; $("play").textContent = "Play"; }

function canvasPoint(e) {
  const r = canvas.getBoundingClientRect();
  // the canvas keeps its square shape inside the box (aspect-ratio + margin auto)
  const side = Math.min(r.width, r.height), left = r.left + (r.width - side) / 2, top = r.top + (r.height - side) / 2;
  return { x: ((e.clientX - left) * SIZE) / side, y: ((e.clientY - top) * SIZE) / side, left, top, side, r };
}
function nearest(pt) {
  let best = null, bd = 10 * 10;
  for (const h of state.hits) {
    const d = (h.x - pt.x) ** 2 + (h.y - pt.y) ** 2;
    if (d < bd) { bd = d; best = h; }
  }
  return best;
}
canvas.addEventListener("mousemove", (e) => {
  const pt = canvasPoint(e), hit = nearest(pt), tip = $("tip");
  canvas.style.cursor = hit ? "pointer" : "";
  if (!hit) { tip.hidden = true; return; }
  tip.innerHTML = state.mode === "heatmap" ? heatTip(hit) : state.mode === "search" ? esc(hit.text)
    : state.mode === "utility" ? utilTip(hit) : overlayTip(hit);
  const box = $("view").getBoundingClientRect();
  tip.style.left = `${e.clientX - box.left + 14}px`;
  tip.style.top = `${e.clientY - box.top + 14}px`;
  tip.hidden = false;
});
canvas.addEventListener("mouseleave", () => { $("tip").hidden = true; });
canvas.addEventListener("click", (e) => {
  if (state.mode === "search") { placeMark(canvasPoint(e)); return; }
  const hit = nearest(canvasPoint(e));
  if (!hit) return;
  if (state.mode === "utility") { pickGroup(hit.p[12]); return; }
  if (state.mode === "heatmap") window.open(replayUrl(hit.p[3], hit.p[4], hit.p[6] - 2), "_blank");
  else { const r = state.ov.rounds[hit.i]; window.open(replayUrl(r.match_id, r.round, state.t - r.freeze_end_s - 2), "_blank"); }
});

function setLevel(level) {
  state.level = level;
  $("levelbox").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.level === level));
  draw();
}
$("levelbox").querySelectorAll("button").forEach((b) => b.onclick = () => setLevel(b.dataset.level));
document.querySelectorAll(".tabs button").forEach((b) => b.onclick = () => setMode(b.dataset.mode));
document.querySelectorAll("input[name=who]").forEach((r) => r.onchange = showWho);
// Typing a name picks whose rounds it is: a name in the Player box means Player, in the Team box Team. Before, the
// Player box showed even with Team ticked (a style hid nothing), and its name was quietly ignored.
for (const [id, who] of [["f-player", "player"], ["f-team", "team"]]) {
  $(id).addEventListener("input", () => {
    const r = $("form").querySelector(`input[name=who][value=${who}]`);
    if ($(id).value.trim() && !r.checked) { r.checked = true; showWho(); }
  });
}
$("form").onsubmit = (e) => { e.preventDefault(); show(); };
// A new map: what was shown for the old map is shown again for this one, without pressing Show again. A situation
// search is not re-run (its sketch was drawn on the old map): its results are cleared instead.
$("f-map").onchange = async () => {
  const shown = { heatmap: state.heat, overlay: state.ov, utility: state.util }[state.mode];
  await setMap($("f-map").value);
  if (shown) { show(); return; }
  if (state.mode === "search" && state.found) { state.found = null; $("sample").textContent = "Press Show to search this map."; }
  draw();
};
for (const id of ["smooth", "gain"]) $(id).oninput = () => draw();
for (const id of ["dots", "trails", "theirs", "u_lines"]) $(id).onchange = () => draw();
$("u_rep").onchange = () => { if (state.util) showUtilInfo(state.ugroup); draw(); };
$("play").onclick = () => (state.playing ? stop() : play());
$("slider").oninput = () => { stop(); state.t = Number($("slider").value); draw(); };
document.addEventListener("keydown", (e) => {
  if (e.target.closest("form")) return;
  if (e.code === "Space" && state.mode === "overlay") { e.preventDefault(); state.playing ? stop() : play(); }
  if (e.code === "KeyU" && !$("levelbox").hidden) setLevel("upper");
  if (e.code === "KeyL" && !$("levelbox").hidden) setLevel("lower");
  if (state.mode === "overlay" && state.ov && (e.code === "ArrowRight" || e.code === "ArrowLeft")) {
    stop();
    state.t = Math.min(state.ov.range[1], Math.max(state.ov.range[0], state.t + (e.code === "ArrowRight" ? 2 : -2)));
    draw();
  }
});

// --- save the picked rounds as a playlist (D-106) -----------------------------------------------------------------------
$("plsave").onclick = async () => {
  const p = params();
  const name = $("plname").value.trim();
  if (!p.get("map")) { $("plmsg").textContent = "Pick a map first."; return; }
  if (!name) { $("plmsg").textContent = "Give the playlist a name."; return; }
  const filters = {};
  for (const [k, v] of p.entries()) {
    if (!["kind", "from_s", "to_s", "align", "max_rounds", "types", "u_from", "u_to"].includes(k)) filters[k] = v;
  }
  const types = [...$("pltypes").querySelectorAll("input:checked")].map((i) => i.value);
  $("plmsg").textContent = types.length ? "Finding the flagged moments (this can take a little while)..." : "Saving...";
  try {
    const r = await fetch("/api/playlists", {
      method: "POST",
      headers: { "content-type": "application/json", "x-stratmax-token": TOKEN },
      body: JSON.stringify({ name, filters, mistake_types: types.length ? types : null, limit: 200 }),
    });
    const out = await r.json();
    if (!r.ok) throw new Error(out.error || r.statusText);
    $("plmsg").innerHTML = `Saved "${esc(out.name)}" with ${out.items.length} items. ` +
      `<a href="/replay?playlist=${out.id}" target="_blank">Play it in the replay</a>` +
      (out.notes.length > 1 ? `<br>${esc(out.notes.slice(1).join(" "))}` : "");
  } catch (e) { $("plmsg").textContent = e.message; }
};

(async () => {
  try {
    await loadOptions(null);
    const ready = restore();
    await setMap($("f-map").value);
    if (ready) await show(); else draw();
  } catch (e) { $("status").textContent = e.message; }
})();
