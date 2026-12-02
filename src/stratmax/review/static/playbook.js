// StratMax strat board (Phase 12f, D-114): draw a play from scratch or edit one made from a round, play it back, and
// find it in your rounds. A play: players (slots) with spots at times after freeze end, grenades with where and when
// they land, drawings, target site (D-107).
"use strict";

const $ = (id) => document.getElementById(id);
const canvas = $("map"), ctx = canvas.getContext("2d");
const TOKEN = document.querySelector('meta[name="stratmax-token"]').content;
const SLOT_COLOURS = ["#ffd60a", "#3cdce6", "#ff6b6b", "#7bd389", "#c792ea"];
const SIDE_COLOURS = { T: "#eca028", CT: "#3caae6" };
const NADE = { smoke: ["S", "#cfd6de", "smoke"], fire: ["M", "#ff8a1f", "molotov"], flash: ["F", "#ffffff", "flash"], he: ["H", "#ff4d4d", "HE"] };
const SHAPE_COLOURS = { yellow: "#ffd60a", white: "#f5f5f5", red: "#ff4646", cyan: "#3cdce6", green: "#5adc6e", magenta: "#eb5aeb" };
const state = {
  map: null, mapInfo: null, img: { upper: null, lower: null }, level: "upper", play: null, dirty: false,
  tool: "select", colour: "yellow", t: 0, playing: false, drag: null, hits: [], current: null, mouse: null,
  selected: null, undo: [], redo: [], view: null, pan: null,
};

async function api(path) {
  const r = await fetch(path);
  const body = await r.json();
  if (!r.ok) throw new Error(body.error || r.statusText);
  return body;
}
async function post(path, body) {
  const r = await fetch(path, { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": TOKEN }, body: JSON.stringify(body) });
  const out = await r.json();
  if (!r.ok) throw new Error(out.error || r.statusText);
  return out;
}
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]); }
function loadImage(src) { return new Promise((ok, fail) => { const i = new Image(); i.onload = () => ok(i); i.onerror = fail; i.src = src; }); }
const replayUrl = (mid, round, s) => `/replay?match=${encodeURIComponent(mid)}&round=${round}&t=${Math.max(0, Math.round(s ?? 0))}`;
const key = (t) => (Math.round(t * 2) / 2).toFixed(1);  // spots and windows snap to half seconds
const msg = (t) => { $("emsg").textContent = t; };

// --- the play --------------------------------------------------------------------------------------------------------
function blankPlay(map) {
  return {
    id: null, name: "New play", map, side: "T", team: "my team", variant_of: null, target_site: null, buys: [],
    notes: null, private: false, threshold: 0.7, tolerance: { distance: 500, utility_distance: 350, time: 4 },
    slots: [], utility: [], shapes: [], examples: [], created: null, updated: null,
  };
}
function times(s) { return Object.keys(s.at).map(Number).sort((a, b) => a - b); }
function slotPos(s, t) {  // where the slot stands at time t: its spots, walked in straight lines between them
  const ts = times(s);
  if (!ts.length) return null;
  if (t <= ts[0]) return spot(s, ts[0]);
  for (let i = 1; i < ts.length; i++) {
    if (t <= ts[i]) {
      const a = spot(s, ts[i - 1]), b = spot(s, ts[i]), f = (t - ts[i - 1]) / (ts[i] - ts[i - 1]);
      return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];
    }
  }
  return spot(s, ts[ts.length - 1]);
}
function spot(s, t) { return s.at[Object.keys(s.at).find((k) => Number(k) === t)]; }
function setSpot(s, t, xyz) {
  for (const k of Object.keys(s.at)) if (Number(k) === Number(key(t))) delete s.at[k];
  s.at[key(t)] = xyz;
}
function playLength(p) {
  let m = 0;
  for (const s of p.slots) for (const t of times(s)) m = Math.max(m, t);
  for (const u of p.utility) m = Math.max(m, u.window[1]);
  return m;
}

// undo / redo: a copy of the play before each change
function change(fn) {
  if (!state.play) return;
  state.undo.push(JSON.stringify(state.play));
  if (state.undo.length > 80) state.undo.shift();
  state.redo = [];
  fn();
  state.dirty = true;
  msg("Unsaved changes.");
  refresh();
}
function undo() { if (!state.undo.length) return; state.redo.push(JSON.stringify(state.play)); state.play = JSON.parse(state.undo.pop()); state.dirty = true; refresh(); }
function redo() { if (!state.redo.length) return; state.undo.push(JSON.stringify(state.play)); state.play = JSON.parse(state.redo.pop()); state.dirty = true; refresh(); }

// the real height at a spot (heights matter when the play is matched to rounds)
async function heightAt(x, y) {
  const m = state.mapInfo;
  const guess = m.lower_below == null ? 0 : state.level === "lower" ? m.lower_below - 150 : m.lower_below + 150;
  try {
    const r = await post(`/api/playbook/${state.map}/heights`, { points: [[x, y, state.level]] });
    return r.z[0] ?? guess;
  } catch { return guess; }
}

// --- map, plays -------------------------------------------------------------------------------------------------------
async function setMap(map) {
  state.map = map;
  state.mapInfo = await api(`/api/map/${map}`);
  state.img.upper = await loadImage(`/api/radar/${map}`);
  state.img.lower = state.mapInfo.has_lower ? await loadImage(`/api/radar/${map}?lower=1`) : null;
  $("levelbox").hidden = !state.mapInfo.has_lower;
  if (!state.mapInfo.has_lower) state.level = "upper";
  fit();
  await listPlays();
}

async function listPlays(select) {
  const { plays } = await api(`/api/playbook?map=${encodeURIComponent(state.map)}`);
  $("psel").innerHTML = '<option value="">pick a play</option>' + plays.map((p) =>
    `<option value="${esc(p.id)}">${esc(p.name)} (${esc(p.side)}${p.target_site ? " " + esc(p.target_site) : ""}, ${p.slots} players)${p.private ? ", private" : ""}</option>`).join("");
  if (select) { $("psel").value = select; await openPlay(select); }
  else if (!state.play) refresh();
}

async function openPlay(id) {
  if (state.dirty && !confirm("Drop the unsaved changes to this play?")) { $("psel").value = state.play?.id || ""; return; }
  if (!id) { state.play = null; refresh(); return; }
  state.play = await api(`/api/playbook/${state.map}/${encodeURIComponent(id)}`);
  state.play.shapes = state.play.shapes || [];
  for (const s of state.play.slots) { s.buy = s.buy || null; s.job = s.job || null; }
  state.dirty = false; state.undo = []; state.redo = []; state.selected = null;
  history.replaceState(null, "", `/playbook?map=${state.map}&play=${encodeURIComponent(id)}`);
  state.t = 0;
  const len = Math.max(30, Math.ceil((playLength(state.play) + 10) / 5) * 5);
  $("plen").value = len;
  $("repbox").textContent = ""; $("rrounds").innerHTML = ""; $("plbox2").hidden = true;
  fillForm();
  showExamples();
  refresh();
}

function newPlay() {
  if (state.dirty && !confirm("Drop the unsaved changes to this play?")) return;
  state.play = blankPlay(state.map);
  state.dirty = true; state.undo = []; state.redo = []; state.selected = null; state.t = 0;
  $("psel").value = ""; $("plen").value = 40;
  $("repbox").textContent = "Save the play first, then StratMax can look for it."; $("rrounds").innerHTML = ""; $("plbox2").hidden = true;
  fillForm();
  showExamples();
  setTool("player");
  msg("New play: move the timeline to a time, then click the map to place your players.");
  refresh();
}

// --- form, cards, lists -----------------------------------------------------------------------------------------------
function fillForm() {
  const p = state.play;
  $("editbox").hidden = !p; $("empty").hidden = !!p;
  if (!p) return;
  $("e-name").value = p.name; $("e-side").value = p.side; $("e-side").disabled = !!p.id;
  $("e-site").value = p.target_site || ""; $("e-team").value = p.team || ""; $("e-variant").value = p.variant_of || "";
  $("e-buys").value = (p.buys || []).join(", "); $("e-notes").value = p.notes || "";
  $("e-dist").value = p.tolerance.distance; $("e-udist").value = p.tolerance.utility_distance;
  $("e-time").value = p.tolerance.time; $("e-thr").value = p.threshold; $("e-private").checked = !!p.private;
  $("delete").hidden = !p.id; $("run").disabled = !p.id;
}
function formToPlay() {
  const p = state.play;
  p.name = $("e-name").value.trim() || "Unnamed play"; p.side = $("e-side").value; p.target_site = $("e-site").value || null;
  p.team = $("e-team").value.trim() || "my team"; p.variant_of = $("e-variant").value.trim() || null;
  p.notes = $("e-notes").value.trim() || null; p.buys = $("e-buys").value.split(",").map((x) => x.trim()).filter(Boolean);
  p.tolerance = { distance: Number($("e-dist").value), utility_distance: Number($("e-udist").value), time: Number($("e-time").value) };
  p.threshold = Number($("e-thr").value); p.private = $("e-private").checked;
}
for (const id of ["e-name", "e-side", "e-site", "e-team", "e-variant", "e-buys", "e-notes", "e-dist", "e-udist", "e-time", "e-thr", "e-private"]) {
  $(id).addEventListener("input", () => { if (!state.play) return; state.dirty = true; msg("Unsaved changes."); formToPlay(); summary(); draw(); });
}

function summary() {
  const p = state.play;
  if (!p) return;
  const n = {};
  for (const u of p.utility) n[u.type] = (n[u.type] || 0) + 1;
  const len = playLength(p);
  $("summary").innerHTML = `<dt>Players</dt><dd>${p.slots.length} ${esc(p.side)}</dd>` +
    `<dt>Grenades</dt><dd>${Object.entries(n).map(([k, v]) => `${v} ${NADE[k][2]}`).join(", ") || "none"}</dd>` +
    `<dt>Length</dt><dd>${len ? len.toFixed(1) + " s after freeze end" : "-"}</dd>` +
    `<dt>Buy</dt><dd>${esc((p.buys || []).join(", ") || "any")}</dd>` +
    `<dt>Drawings</dt><dd>${p.shapes.length}</dd>`;
}

function cards() {
  const p = state.play;
  if (!p) { $("slots").innerHTML = ""; $("nades").innerHTML = ""; $("shapes").innerHTML = ""; return; }
  $("slots").innerHTML = p.slots.map((s, i) => `<div class="scard${state.selected === i ? " on" : ""}" data-i="${i}">` +
    `<div class="shead"><span class="num" style="background:${SLOT_COLOURS[i % 5]}">${i + 1}</span>` +
    `<input data-k="name" value="${esc(s.name)}" maxlength="40" title="Role or name">` +
    `<button data-act="del" title="Remove this player">&#10005;</button></div>` +
    `<label>Always this player <input data-k="player" value="${esc(s.player || "")}" placeholder="anyone who fits"></label>` +
    `<label>Buys <input data-k="buy" value="${esc(s.buy || "")}" maxlength="120" placeholder="e.g. AK, 2 flashes, smoke"></label>` +
    `<label>Job <textarea data-k="job" rows="2" maxlength="300" placeholder="what this player does">${esc(s.job || "")}</textarea></label>` +
    `<div class="wps" title="Spots: click one to jump to that time">${times(s).map((t) => `<span data-t="${t}">${t.toFixed(1)} s</span>`).join("")}</div></div>`).join("") ||
    '<p class="muted small">No players yet: pick <b>Player</b> and click the map.</p>';
  for (const c of $("slots").children) {
    if (!c.dataset.i) continue;
    const i = Number(c.dataset.i), s = p.slots[i];
    c.onclick = (e) => { if (e.target.closest("input, textarea, button")) return; state.selected = state.selected === i ? null : i; cards(); draw(); };
    for (const k of ["name", "player", "buy", "job"]) {
      c.querySelector(`[data-k="${k}"]`).addEventListener("change", (e) => change(() => { s[k] = e.target.value.trim() || (k === "name" ? `Player ${i + 1}` : null); }));
    }
    c.querySelector('[data-act="del"]').onclick = () => change(() => { p.slots.splice(i, 1); state.selected = null; });
    c.querySelectorAll(".wps span").forEach((w) => (w.onclick = () => seek(Number(w.dataset.t))));
  }
  $("nades").innerHTML = p.utility.map((u, i) => `<li data-i="${i}"><b title="${esc(NADE[u.type][2])}">${NADE[u.type][0]}</b>` +
    `<input class="lbl" data-k="label" value="${esc(u.label || "")}" placeholder="${esc(NADE[u.type][2])}" maxlength="60">` +
    `<input data-k="from" type="number" step="0.5" min="0" value="${u.window[0]}" title="lands from (s)">` +
    `<input data-k="to" type="number" step="0.5" min="0" value="${u.window[1]}" title="lands until (s)">` +
    `<button data-act="del" title="Remove">&#10005;</button></li>`).join("") || '<li class="muted small">none</li>';
  for (const li of $("nades").querySelectorAll("li[data-i]")) {
    const u = p.utility[Number(li.dataset.i)];
    li.querySelector('[data-k="label"]').onchange = (e) => change(() => { u.label = e.target.value.trim() || null; });
    li.querySelector('[data-k="from"]').onchange = (e) => change(() => { u.window[0] = Math.min(Number(e.target.value), u.window[1]); });
    li.querySelector('[data-k="to"]').onchange = (e) => change(() => { u.window[1] = Math.max(Number(e.target.value), u.window[0]); });
    li.querySelector('[data-act="del"]').onclick = () => change(() => p.utility.splice(Number(li.dataset.i), 1));
  }
  $("shapes").innerHTML = p.shapes.map((s, i) => `<li data-i="${i}"><span style="color:${SHAPE_COLOURS[s.colour]}">&#9632;</span> ${esc(s.kind)}${s.text ? ": " + esc(s.text) : ""}` +
    ` <button data-act="del" title="Remove">&#10005;</button></li>`).join("") || '<li class="muted small">none</li>';
  for (const li of $("shapes").querySelectorAll("li[data-i]")) li.querySelector('[data-act="del"]').onclick = () => change(() => p.shapes.splice(Number(li.dataset.i), 1));
}

function marks() {
  const p = state.play, len = Number($("plen").value);
  if (!p) { $("marks").innerHTML = ""; return; }
  const at = (t) => `${Math.min(100, (t / len) * 100)}%`;
  let h = "";
  p.utility.forEach((u) => { h += `<i class="win" style="left:${at(u.window[0])};width:calc(${at(u.window[1])} - ${at(u.window[0])});background:${NADE[u.type][1]}" title="${esc(u.label || NADE[u.type][2])} lands ${u.window[0]}-${u.window[1]} s" data-t="${u.window[0]}"></i>`; });
  p.slots.forEach((s, i) => times(s).forEach((t) => { h += `<i style="left:${at(t)};background:${SLOT_COLOURS[i % 5]}" title="${esc(s.name)}: spot at ${t.toFixed(1)} s" data-t="${t}"></i>`; }));
  $("marks").innerHTML = h;
  for (const i of $("marks").children) i.onclick = () => seek(Number(i.dataset.t));
}

function refresh() { fillFormIfNeeded(); summary(); cards(); marks(); draw(); }
function fillFormIfNeeded() { $("editbox").hidden = !state.play; $("empty").hidden = !!state.play; }

// --- drawing ----------------------------------------------------------------------------------------------------------
function toPx(x, y) { const m = state.mapInfo; return [(x - m.pos_x) / m.scale, (m.pos_y - y) / m.scale]; }
function toGame(px, py) { const m = state.mapInfo; return [px * m.scale + m.pos_x, m.pos_y - py * m.scale]; }
function onLevel(z) { const m = state.mapInfo; return m.lower_below == null || (state.level === "lower") === (z < m.lower_below); }
function nadeVisible(u, t) {
  if (!$("timed").checked) return 1;
  if (t < u.window[0] - 1) return 0;
  return t <= u.window[1] + 8 ? 1 : 0.35;  // a smoke stays a while after it lands
}

function drawShape(s, alpha, preview) {
  const pts = s.points.map(([x, y]) => toPx(x, y));
  if (preview) pts.push(preview);
  const c = SHAPE_COLOURS[s.colour] || SHAPE_COLOURS.yellow;
  ctx.globalAlpha = alpha; ctx.strokeStyle = c; ctx.fillStyle = c; ctx.lineWidth = 4; ctx.lineJoin = "round"; ctx.lineCap = "round";
  if (s.kind !== "text") {
    ctx.beginPath(); pts.forEach(([a, b], i) => (i ? ctx.lineTo(a, b) : ctx.moveTo(a, b)));
    if (s.kind === "zone" && pts.length > 2) { ctx.closePath(); ctx.save(); ctx.globalAlpha = alpha * 0.22; ctx.fill(); ctx.restore(); }
    ctx.stroke();
    if (s.kind === "arrow" && pts.length > 1) {
      const [x1, y1] = pts[pts.length - 2], [x2, y2] = pts[pts.length - 1], ang = Math.atan2(y2 - y1, x2 - x1);
      ctx.beginPath(); ctx.moveTo(x2, y2);
      ctx.lineTo(x2 - 22 * Math.cos(ang - 0.45), y2 - 22 * Math.sin(ang - 0.45)); ctx.lineTo(x2 - 22 * Math.cos(ang + 0.45), y2 - 22 * Math.sin(ang + 0.45));
      ctx.closePath(); ctx.fill();
    }
  }
  if (s.text) {
    const [a, b] = pts[0];
    ctx.font = "bold 17px system-ui"; ctx.lineWidth = 4; ctx.strokeStyle = "rgba(0,0,0,.85)";
    ctx.strokeText(s.text, a + 6, b - 6); ctx.fillText(s.text, a + 6, b - 6);
  }
  ctx.globalAlpha = 1; ctx.lineWidth = 1;
}

function draw() {
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = "#101215"; ctx.fillRect(0, 0, 1024, 1024);
  const v = state.view || { x: 0, y: 0, size: 1024 }, k = 1024 / v.size;
  ctx.setTransform(k, 0, 0, k, -v.x * k, -v.y * k);
  const img = state.level === "lower" && state.img.lower ? state.img.lower : state.img.upper;
  if (img) ctx.drawImage(img, 0, 0, 1024, 1024);
  ctx.fillStyle = "rgba(8,9,12,.22)"; ctx.fillRect(-1024, -1024, 3072, 3072);
  state.hits = [];
  const p = state.play, t = state.t;
  $("clock").textContent = `${t.toFixed(1)} s`;
  $("slider").value = t;
  if (!p) return;
  for (const s of p.shapes) drawShape(s, s.level === state.level || !state.mapInfo.has_lower ? 0.95 : 0.3);
  if (state.current) drawShape(state.current, 0.95, state.mouse);
  p.utility.forEach((u, i) => {
    const vis = nadeVisible(u, t);
    if (!vis) return;
    const [a, b] = toPx(u.land[0], u.land[1]), [letter, col] = NADE[u.type], here = onLevel(u.land[2]) ? 1 : 0.35;
    const r = (u.type === "smoke" ? 144 : u.type === "fire" ? 120 : 60) / state.mapInfo.scale;
    ctx.globalAlpha = 0.25 * vis * here; ctx.fillStyle = col; ctx.beginPath(); ctx.arc(a, b, r, 0, 2 * Math.PI); ctx.fill();
    ctx.globalAlpha = 0.9 * vis * here; ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.stroke();
    ctx.fillStyle = "#111"; ctx.font = "bold 14px system-ui"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillStyle = col; ctx.beginPath(); ctx.arc(a, b, 10, 0, 2 * Math.PI); ctx.fill();
    ctx.fillStyle = "#111"; ctx.fillText(letter, a, b + 1); ctx.textAlign = "start"; ctx.textBaseline = "alphabetic";
    ctx.globalAlpha = 1; ctx.lineWidth = 1;
    state.hits.push({ x: a, y: b, kind: "nade", i, text: `${u.label || NADE[u.type][2]}: lands ${u.window[0]}-${u.window[1]} s` });
  });
  p.slots.forEach((s, i) => {
    const col = SLOT_COLOURS[i % 5], ts = times(s);
    ctx.strokeStyle = col; ctx.lineWidth = 2.5; ctx.setLineDash([7, 6]); ctx.globalAlpha = state.selected == null || state.selected === i ? 0.8 : 0.25;
    ctx.beginPath(); ts.forEach((tt, j) => { const q = spot(s, tt), [a, b] = toPx(q[0], q[1]); j ? ctx.lineTo(a, b) : ctx.moveTo(a, b); }); ctx.stroke();
    ctx.setLineDash([]);
    for (const tt of ts) { const q = spot(s, tt), [a, b] = toPx(q[0], q[1]); ctx.fillStyle = col; ctx.beginPath(); ctx.arc(a, b, 3.5, 0, 2 * Math.PI); ctx.fill(); }
    ctx.globalAlpha = 1;
    const pos = slotPos(s, t);
    if (!pos) return;
    const [a, b] = toPx(pos[0], pos[1]), here = onLevel(pos[2]) ? 1 : 0.35;
    ctx.globalAlpha = here;
    ctx.fillStyle = col; ctx.strokeStyle = SIDE_COLOURS[p.side]; ctx.lineWidth = 4;
    ctx.beginPath(); ctx.arc(a, b, 13, 0, 2 * Math.PI); ctx.fill(); ctx.stroke();
    if (state.selected === i) { ctx.strokeStyle = "#fff"; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(a, b, 18, 0, 2 * Math.PI); ctx.stroke(); }
    ctx.fillStyle = "#111"; ctx.font = "bold 15px system-ui"; ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.fillText(String(i + 1), a, b + 1);
    ctx.textAlign = "start"; ctx.textBaseline = "alphabetic";
    ctx.font = "13px system-ui"; ctx.lineWidth = 3; ctx.strokeStyle = "rgba(0,0,0,.85)"; ctx.fillStyle = "#fff";
    ctx.strokeText(s.name, a + 17, b - 10); ctx.fillText(s.name, a + 17, b - 10);
    ctx.globalAlpha = 1; ctx.lineWidth = 1;
    state.hits.push({ x: a, y: b, kind: "slot", i, text: `${s.name}${s.job ? ": " + s.job : ""}` });
  });
}

// --- tools and mouse --------------------------------------------------------------------------------------------------
function setTool(t) {
  if (state.current) finishShape();
  state.tool = t;
  document.querySelectorAll("#btools [data-tool]").forEach((b) => b.classList.toggle("on", b.dataset.tool === t));
  canvas.style.cursor = t === "select" ? "" : "crosshair";
}
function canvasXY(e) {
  const r = canvas.getBoundingClientRect(), side = Math.min(r.width, r.height);
  const left = r.left + (r.width - side) / 2, top = r.top + (r.height - side) / 2, v = state.view || { x: 0, y: 0, size: 1024 };
  return [v.x + ((e.clientX - left) * v.size) / side, v.y + ((e.clientY - top) * v.size) / side, side];
}
function nearest(x, y) {
  const v = state.view || { size: 1024 }, lim = (18 * v.size) / 1024;
  let best = null, bd = lim * lim;
  for (const h of state.hits) { const d = (h.x - x) ** 2 + (h.y - y) ** 2; if (d < bd) { bd = d; best = h; } }
  return best;
}
function finishShape() {
  const s = state.current;
  state.current = null;
  if (s && s.points.length >= (s.kind === "zone" ? 3 : 2)) change(() => state.play.shapes.push(s));
  else draw();
}

canvas.addEventListener("contextmenu", (e) => e.preventDefault());
canvas.addEventListener("mousedown", async (e) => {
  const [x, y, side] = canvasXY(e);
  const h = nearest(x, y);
  if (e.button === 2) {
    if (h && h.kind === "slot" && state.play) {  // right-click a player: remove its spot at this time
      const s = state.play.slots[h.i], k = times(s).find((tt) => Math.abs(tt - state.t) < 0.26);
      if (k != null && times(s).length > 1) change(() => { delete s.at[Object.keys(s.at).find((kk) => Number(kk) === k)]; });
      else msg(times(s).length > 1 ? "That player has no spot at this time (move the timeline onto one of its spots)." : "A player needs at least one spot; remove it on its card.");
      return;
    }
    state.pan = { x: e.clientX, y: e.clientY, v: { ...(state.view || { x: 0, y: 0, size: 1024 }) }, side };
    return;
  }
  if (!state.play || e.button !== 0) return;
  const [gx, gy] = toGame(x, y);
  const t = state.tool;
  if (t === "select") { if (h) { state.drag = h; state.dragFrom = JSON.stringify(state.play); } return; }
  if (t === "player") {
    if (state.play.slots.length >= 5) { msg("A play has at most 5 players."); return; }
    const z = await heightAt(gx, gy), i = state.play.slots.length;
    change(() => { const s = { name: `Player ${i + 1}`, player: null, buy: null, job: null, at: {} }; setSpot(s, state.t, [Math.round(gx), Math.round(gy), z]); state.play.slots.push(s); state.selected = i; });
    return;
  }
  if (NADE[t]) {
    if (state.play.utility.length >= 20) { msg("A play has at most 20 grenades."); return; }
    const z = await heightAt(gx, gy), a = Math.max(0, Number(key(state.t - 2)));
    change(() => state.play.utility.push({ type: t, land: [Math.round(gx), Math.round(gy), z], window: [a, a + 6], label: null }));
    return;
  }
  if (t === "text") {
    const text = prompt("Label text:");
    if (text && text.trim()) change(() => state.play.shapes.push({ kind: "text", points: [[Math.round(gx), Math.round(gy)]], colour: state.colour, level: state.level, text: text.trim().slice(0, 200) }));
    return;
  }
  if (!state.current) state.current = { kind: t, points: [], colour: state.colour, level: state.level };
  state.current.points.push([Math.round(gx), Math.round(gy)]);
  draw();
});
canvas.addEventListener("dblclick", (e) => { if (state.current) { e.preventDefault(); finishShape(); } });
window.addEventListener("mousemove", (e) => {
  if (state.pan) {
    const k = state.pan.v.size / state.pan.side;
    state.view = clampView({ size: state.pan.v.size, x: state.pan.v.x - (e.clientX - state.pan.x) * k, y: state.pan.v.y - (e.clientY - state.pan.y) * k });
    draw(); return;
  }
  if (e.target !== canvas && !state.drag) return;
  const [x, y] = canvasXY(e);
  if (state.drag) {
    const [gx, gy] = toGame(x, y).map(Math.round), p = state.play, d = state.drag;
    if (d.kind === "slot") { const s = p.slots[d.i], cur = slotPos(s, state.t); setSpot(s, state.t, [gx, gy, cur ? cur[2] : 0]); }
    else { const u = p.utility[d.i]; u.land[0] = gx; u.land[1] = gy; }
    draw(); return;
  }
  if (state.current) { state.mouse = [x, y]; draw(); }
  const h = nearest(x, y), tip = $("tip");
  if (!h) { tip.hidden = true; return; }
  const box = $("view").getBoundingClientRect();
  tip.textContent = h.text; tip.style.left = `${e.clientX - box.left + 14}px`; tip.style.top = `${e.clientY - box.top + 14}px`; tip.hidden = false;
});
window.addEventListener("mouseup", async () => {
  state.pan = null;
  const d = state.drag;
  if (!d) return;
  state.drag = null;
  const p = state.play;
  const before = state.dragFrom;
  state.undo.push(before); state.redo = []; state.dirty = true; msg("Unsaved changes.");
  const pt = d.kind === "slot" ? spot(p.slots[d.i], Number(key(state.t))) : p.utility[d.i].land;
  pt[2] = await heightAt(pt[0], pt[1]);
  refresh();
});

// --- zoom -------------------------------------------------------------------------------------------------------------
function clampView(v) {
  v.size = Math.max(160, Math.min(1024, v.size));
  v.x = Math.max(-v.size * 0.25, Math.min(1024 - v.size * 0.75, v.x));
  v.y = Math.max(-v.size * 0.25, Math.min(1024 - v.size * 0.75, v.y));
  return v;
}
function fit() {
  const img = state.level === "lower" && state.img.lower ? state.img.lower : state.img.upper;
  if (!img) return;
  const c = document.createElement("canvas"); c.width = c.height = 256;
  const g = c.getContext("2d"); g.drawImage(img, 0, 0, 256, 256);
  const d = g.getImageData(0, 0, 256, 256).data;
  let x0 = 256, y0 = 256, x1 = 0, y1 = 0;
  for (let y = 0; y < 256; y++) for (let x = 0; x < 256; x++) {
    const i = (y * 256 + x) * 4;
    if (d[i + 3] > 20 && d[i] + d[i + 1] + d[i + 2] > 40) { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); }
  }
  if (x1 <= x0) { state.view = { x: 0, y: 0, size: 1024 }; draw(); return; }
  const size = Math.min(1024, (Math.max(x1 - x0, y1 - y0) + 12) * 4);
  state.view = clampView({ x: ((x0 + x1) / 2) * 4 - size / 2, y: ((y0 + y1) / 2) * 4 - size / 2, size });
  draw();
}
canvas.addEventListener("wheel", (e) => {
  e.preventDefault();
  const [mx, my] = canvasXY(e), v = state.view || { x: 0, y: 0, size: 1024 }, f = e.deltaY > 0 ? 1.15 : 1 / 1.15;
  const size = Math.max(160, Math.min(1024, v.size * f));
  state.view = clampView({ size, x: mx - ((mx - v.x) * size) / v.size, y: my - ((my - v.y) * size) / v.size });
  draw();
}, { passive: false });

// --- timeline and playback --------------------------------------------------------------------------------------------
function seek(t) { state.t = Math.max(0, Math.min(Number($("plen").value), t)); draw(); }
let last = null;
function frame(now) {
  if (!state.playing) return;
  if (last != null) state.t += (now - last) / 1000;
  last = now;
  const len = Number($("plen").value);
  if (state.t >= len) { state.t = len; stop(); }
  draw();
  if (state.playing) requestAnimationFrame(frame);
}
function play() { if (state.t >= Number($("plen").value)) state.t = 0; state.playing = true; last = null; $("play").textContent = "Pause"; requestAnimationFrame(frame); }
function stop() { state.playing = false; $("play").textContent = "Play"; }
$("play").onclick = () => (state.playing ? stop() : play());
$("slider").oninput = () => { stop(); seek(Number($("slider").value)); };
$("plen").onchange = () => { $("slider").max = $("plen").value; marks(); draw(); };

// --- save, delete, export ---------------------------------------------------------------------------------------------
async function save() {
  if (!state.play) return;
  if (state.current) finishShape();
  formToPlay();
  if (!state.play.slots.length) { msg("Place at least one player before saving."); return; }
  try {
    const p = state.play;
    const res = p.id
      ? await post(`/api/playbook/${state.map}/${encodeURIComponent(p.id)}`, { play: p, base_updated: p.updated })
      : await post("/api/playbook/new", { play: { ...p, id: undefined, map: state.map } });
    state.dirty = false;
    await listPlays(res.play.id);
    msg("Saved (the previous version is kept in history).");
  } catch (e) { msg(e.message); }
}
$("save").onclick = save;
$("delete").onclick = async () => {
  if (!state.play || !state.play.id || !confirm(`Delete the play "${state.play.name}"? A copy stays in data\\playbook\\${state.map}\\history.`)) return;
  try { await post(`/api/playbook/${state.map}/${encodeURIComponent(state.play.id)}/delete`, {}); state.play = null; state.dirty = false; await listPlays(); refresh(); }
  catch (e) { msg(e.message); }
};
$("exportpng").onclick = () => {
  const a = document.createElement("a");
  a.download = `${(state.play?.name || "strat").replace(/[^A-Za-z0-9_-]+/g, "_")}_${state.t.toFixed(1)}s.png`;
  a.href = canvas.toDataURL("image/png");
  a.click();
};
$("newplay").onclick = newPlay;
$("psel").onchange = () => openPlay($("psel").value);
$("undo").onclick = undo; $("redo").onclick = redo;
document.querySelectorAll("#btools [data-tool]").forEach((b) => (b.onclick = () => setTool(b.dataset.tool)));
document.querySelector("#btools .swatches").innerHTML = Object.entries(SHAPE_COLOURS)
  .map(([k, c]) => `<button data-colour="${k}" title="${k}" style="background:${c}"${k === state.colour ? ' class="on"' : ""}></button>`).join("");
document.querySelectorAll("#btools .swatches button").forEach((b) => (b.onclick = () => {
  state.colour = b.dataset.colour;
  document.querySelectorAll("#btools .swatches button").forEach((x) => x.classList.toggle("on", x === b));
}));
$("timed").onchange = draw;

// --- recognition, report, playlist, examples -------------------------------------------------------------------------
const pct = (x) => (x == null ? "-" : `${Math.round(x * 100)} %`);
$("run").onclick = async () => {
  if (!state.play || !state.play.id) return;
  if (state.dirty) { $("repbox").textContent = "Save the play first: the search uses the saved version."; return; }
  $("repbox").textContent = "Looking through the rounds...";
  try {
    const r = await api(`/api/playbook/${state.map}/${encodeURIComponent(state.play.id)}/report?scope=${$("rscope").value}`);
    const slots = r.execution.slots.map((s) => `<tr><td>${esc(s.slot)}</td><td>${pct(s.in_place_rate)} in place</td><td class="muted">${s.checks}</td></tr>`).join("");
    const nades = r.execution.grenades.map((g) => `<tr><td>${esc(g.grenade)}</td><td>${pct(g.found_rate)} landed</td><td class="muted">n ${g.n}</td></tr>`).join("");
    $("repbox").innerHTML = `<b>${esc(r.team)}</b> ran it in <b>${r.run.rounds}</b> of ${r.run.of_rounds} ${esc(state.play.side)} rounds (${esc(r.run.confidence)}). ` +
      `Won ${r.won.rounds} (${pct(r.won.rate)}, n ${r.won.n})${r.reached_site ? `; planted at ${esc(state.play.target_site)} in ${r.reached_site.rounds}` : ""}.` +
      `<table class="t">${slots}${nades}</table>`;
    const first = Math.min(...state.play.slots.flatMap((s) => times(s)));
    $("rrounds").innerHTML = r.rounds.map((x) => `<li data-m="${esc(x.match_id)}" data-r="${x.round}">${esc(x.played_at)} r${x.round} vs ${esc(x.opponent)} ` +
      `<span class="${x.won ? "won" : "lost"}">${x.won ? "W" : "L"}</span> <span class="muted">${x.match_score.toFixed(2)}</span></li>`).join("") || '<li class="muted">Not found in these rounds.</li>';
    for (const li of $("rrounds").querySelectorAll("li[data-m]")) li.onclick = () => window.open(replayUrl(li.dataset.m, li.dataset.r, first - 2), "_blank");
    $("plbox2").hidden = !r.rounds.length;
    $("plname").value = `${state.play.name} (${r.team})`;
  } catch (e) { $("repbox").textContent = e.message; }
};
$("plsave").onclick = async () => {
  try {
    const out = await post(`/api/playbook/${state.map}/${encodeURIComponent(state.play.id)}/playlist`, { name: $("plname").value.trim(), only: $("plonly").value });
    $("plmsg").innerHTML = `Saved "${esc(out.name)}" (${out.items.length} rounds). <a href="/replay?playlist=${out.id}" target="_blank">Play it</a>`;
  } catch (e) { $("plmsg").textContent = e.message; }
};
async function showExamples() {
  const p = state.play;
  $("examples").innerHTML = (p && p.examples.length ? p.examples.map((e) => `<li data-m="${esc(e.match_id)}" data-r="${e.round}">${esc(e.match_id)} round ${e.round}</li>`).join("") : '<li class="muted small">none (drawn from scratch, or add examples from the replay)</li>');
  for (const li of $("examples").querySelectorAll("li[data-m]")) li.onclick = () => window.open(replayUrl(li.dataset.m, li.dataset.r, 0), "_blank");
  $("spread").textContent = "";
  if (!p || !p.id || p.examples.length < 2) return;
  try {
    const s = await api(`/api/playbook/${state.map}/${encodeURIComponent(p.id)}/spread`);
    $("spread").innerHTML = `Over ${s.examples} examples (median / largest distance): ` + s.slots.map((x) => `${esc(x.slot)} ${x.median ?? "-"} / ${x.largest ?? "-"}`).join("; ") +
      `. Suggested "in place within": <b>${s.suggested_distance}</b>. <button id="usesug">Use it</button>`;
    $("usesug").onclick = () => { $("e-dist").value = s.suggested_distance; $("e-dist").dispatchEvent(new Event("input")); };
  } catch (e) { $("spread").textContent = e.message; }
}

// --- keys, floors, help, start ----------------------------------------------------------------------------------------
function setLevel(level) {
  state.level = level;
  $("levelbox").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.level === level));
  fit();
}
$("levelbox").querySelectorAll("button").forEach((b) => (b.onclick = () => setLevel(b.dataset.level)));
const KEYS = { v: "select", p: "player", s: "smoke", m: "fire", f: "flash", h: "he", a: "arrow", t: "text" };
document.addEventListener("keydown", (e) => {
  if (e.target.matches("input, textarea, select")) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") { e.preventDefault(); undo(); return; }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") { e.preventDefault(); redo(); return; }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); save(); return; }
  if (e.key === "Enter" && state.current) { finishShape(); return; }
  if (e.key === "Escape") { if (state.current) { state.current = null; draw(); } else if (!$("help").hidden) $("help").hidden = true; return; }
  if (e.code === "Space") { e.preventDefault(); state.playing ? stop() : play(); return; }
  if (e.key === "ArrowRight") { stop(); seek(state.t + 1); return; }
  if (e.key === "ArrowLeft") { stop(); seek(state.t - 1); return; }
  if (e.key === "?") { $("help").hidden = !$("help").hidden; return; }
  if (e.key === "0") { fit(); return; }
  if (e.key.toLowerCase() === "u" && !$("levelbox").hidden) { setLevel("upper"); return; }
  if (e.key.toLowerCase() === "l" && !$("levelbox").hidden) { setLevel("lower"); return; }
  if (KEYS[e.key.toLowerCase()] && !e.ctrlKey && !e.metaKey) setTool(KEYS[e.key.toLowerCase()]);
});
window.addEventListener("beforeunload", (e) => { if (state.dirty) e.preventDefault(); });
const SEEN = "stratmax.board.help.seen";
$("helpbtn").onclick = () => { $("help").hidden = false; };
$("helpok").onclick = () => { if ($("helpseen").checked) localStorage.setItem(SEEN, "1"); $("help").hidden = true; };
$("help").addEventListener("click", (e) => { if (e.target.id === "help") $("help").hidden = true; });
if (!localStorage.getItem(SEEN)) $("help").hidden = false;
$("pmap").onchange = async () => {
  if (state.dirty && !confirm("Drop the unsaved changes?")) { $("pmap").value = state.map; return; }
  state.play = null; state.dirty = false;
  await setMap($("pmap").value);
  refresh();
};
new ResizeObserver(() => draw()).observe(canvas);

(async () => {
  try {
    const o = await api("/api/views/options");
    $("pmap").innerHTML = o.maps.map((m) => `<option value="${esc(m.map)}">${esc(m.map.replace("de_", ""))}</option>`).join("");
    const q = new URLSearchParams(location.search);
    if (q.get("map")) $("pmap").value = q.get("map");
    if (!$("pmap").value) { $("status").textContent = "No stored matches yet."; return; }
    await setMap($("pmap").value);
    if (q.get("play")) { $("psel").value = q.get("play"); await openPlay(q.get("play")); }
    refresh();
  } catch (e) { $("status").textContent = e.message; }
})();
