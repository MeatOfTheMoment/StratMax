// StratMax map editor (Phase 9b, D-104): zones, jump spots and low-contrast spots on the radar.
"use strict";

const $ = (id) => document.getElementById(id);
const canvas = $("map-canvas"), ctx = canvas.getContext("2d");
const TOKEN = document.body.dataset.token;
const S = {
  map: null, info: null, img: { upper: null, lower: null }, mode: "zones", level: "upper",
  doc: null, zoneVersion: null, zoneFile: null, spots: [], jumpVersion: null, low: [],
  points: [], places: [], pointZone: [],
  sel: null,           // zones: {kind: "poly", i} or {kind: "place", name}; jumps: {i}
  drawing: null,       // corners of a zone being drawn
  drag: null,          // what the mouse is moving
  view: { k: 1, ox: 0, oy: 0 },
  undo: [], dirty: { zones: false, jumps: false, low: false },
};

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
async function api(path, body) {
  const opt = body === undefined ? {} : {
    method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-StratMax-Token": TOKEN },
  };
  const r = await fetch(path, opt);
  const res = await r.json();
  if (!r.ok) throw new Error(res.error || r.statusText);
  return res;
}
const loadImage = (src) => new Promise((ok, fail) => { const i = new Image(); i.onload = () => ok(i); i.onerror = fail; i.src = src; });
function status(text, bad) { $("status").textContent = text; $("status").style.color = bad ? "#ff8080" : ""; }

// --- coordinates ----------------------------------------------------------------------------------------------------
const toPx = (x, y) => [(x - S.info.pos_x) / S.info.scale, (S.info.pos_y - y) / S.info.scale];
const toWorld = (px, py) => [px * S.info.scale + S.info.pos_x, S.info.pos_y - py * S.info.scale];
function eventPx(e) {  // mouse position in radar pixels (0..1024), with zoom and pan undone
  const r = canvas.getBoundingClientRect();
  const sx = (e.clientX - r.left) * 1024 / r.width, sy = (e.clientY - r.top) * 1024 / r.height;
  return [sx / S.view.k + S.view.ox, sy / S.view.k + S.view.oy];
}
const lowerLevel = () => S.info.lower_below != null && S.level === "lower";
function setLevel(level) {  // the Upper floor / Lower floor buttons on the top bar
  S.level = level;
  $("levelbox").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.level === level));
  draw();
}
function onLevel(z) { return S.info.lower_below == null || (z < S.info.lower_below) === lowerLevel(); }
function polyOnLevel(p) {
  if (S.info.lower_below == null) return true;
  return lowerLevel() ? p.z[0] < S.info.lower_below : p.z[1] >= S.info.lower_below;
}

// --- zones as the analysis sees them (same order and rules as maps/zones.py) ------------------------------------------
function inPoly(x, y, pts) {
  let inside = false;
  for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
    const [x1, y1] = pts[i], [x2, y2] = pts[j];
    if ((y1 > y) !== (y2 > y) && x < x1 + (y - y1) * (x2 - x1) / (y2 - y1)) inside = !inside;
  }
  return inside;
}
function zoneOf(x, y, z, place) {
  for (const p of S.doc.polygons) {
    if (z < p.z[0] || z > p.z[1]) continue;
    if (p.within?.length && !p.within.includes(place)) continue;
    if (inPoly(x, y, p.polygon)) return p.zone;
  }
  const spec = S.doc.places[place];
  return spec ? spec.zone : place || null;
}
function assignPoints() {
  S.pointZone = S.points.map(([x, y, z, pi]) => zoneOf(x, y, z, S.places[pi]));
}
function zoneName(id) {
  const p = S.doc.polygons.find((q) => q.zone === id);
  if (p) return p.name;
  const pl = Object.values(S.doc.places).find((q) => q.zone === id);
  return pl ? pl.name : id;
}
const colourCache = new Map();
function colour(id) {
  if (!colourCache.has(id)) {
    let h = 0;
    for (const c of String(id)) h = (h * 31 + c.charCodeAt(0)) >>> 0;
    colourCache.set(id, `hsl(${h % 360} 75% 60%)`);
  }
  return colourCache.get(id);
}
const allAreas = () => [...new Set([...Object.values(S.doc.places).map((p) => p.area), ...S.doc.polygons.map((p) => p.area)].filter(Boolean))].sort();

// --- undo and changes --------------------------------------------------------------------------------------------------
function snapshot() { return JSON.stringify({ doc: S.doc, spots: S.spots, low: S.low }); }
function change(part, fn) {
  S.undo.push({ state: snapshot(), dirty: { ...S.dirty } });
  if (S.undo.length > 200) S.undo.shift();
  fn();
  S.dirty[part] = true;
  if (part === "zones") assignPoints();
  refresh();
}
function undo() {
  const u = S.undo.pop();
  if (!u) return;
  const s = JSON.parse(u.state);
  S.doc = s.doc; S.spots = s.spots; S.low = s.low; S.dirty = u.dirty;
  if (S.sel?.kind === "poly" && !S.doc.polygons[S.sel.i]) S.sel = null;
  if (S.mode === "jumps" && S.sel && !S.spots[S.sel.i]) S.sel = null;
  assignPoints();
  refresh();
}
function refresh() {
  $("undo").disabled = !S.undo.length;
  const any = S.dirty.zones || S.dirty.jumps || S.dirty.low;
  $("save").disabled = !any;
  if (any) status("unsaved changes: " + Object.entries(S.dirty).filter(([, v]) => v).map(([k]) => ({ zones: "zones", jumps: "jump spots", low: "low-contrast spots" })[k]).join(", "));
  panel();
  draw();
}

// --- loading --------------------------------------------------------------------------------------------------------------
async function loadMap(m) {
  if ((S.dirty.zones || S.dirty.jumps || S.dirty.low) && !confirm("Leave this map without saving your changes?")) {
    $("map").value = S.map; return;
  }
  status("loading " + m + "...");
  const st = await api(`/api/editor/${encodeURIComponent(m)}`);
  S.map = st.map; S.info = st.info;
  S.doc = st.zones.doc; S.zoneVersion = st.zones.version; S.zoneFile = st.zones.file;
  S.spots = st.jumps.spots; S.jumpVersion = st.jumps.version; S.low = st.low_contrast;
  S.points = st.positions.points; S.places = st.positions.places;
  S.sel = null; S.drawing = null; S.undo = []; S.dirty = { zones: false, jumps: false, low: false };
  S.view = { k: 1, ox: 0, oy: 0 };
  $("map").innerHTML = st.maps.map((x) => `<option${x === S.map ? " selected" : ""}>${esc(x)}</option>`).join("");
  S.img.upper = await loadImage(`/api/radar/${S.map}`);
  S.img.lower = S.info.has_lower ? await loadImage(`/api/radar/${S.map}?lower=1`) : null;
  $("levelbox").hidden = !S.info.has_lower;
  history.replaceState(null, "", `/editor?map=${S.map}`);
  assignPoints();
  status(`${S.points.length.toLocaleString()} stored positions shown; zones from ${S.zoneFile || "(no zone file yet)"}`);
  refresh();
}

// --- drawing ---------------------------------------------------------------------------------------------------------------
function draw() {
  if (!S.info) return;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, 1024, 1024);
  ctx.setTransform(S.view.k, 0, 0, S.view.k, -S.view.ox * S.view.k, -S.view.oy * S.view.k);
  const img = lowerLevel() && S.img.lower ? S.img.lower : S.img.upper;
  ctx.drawImage(img, 0, 0, 1024, 1024);
  const r = 1.6 / Math.sqrt(S.view.k);
  const lowZones = new Set(S.low.map((s) => s.zone));
  for (let i = 0; i < S.points.length; i++) {
    const [x, y, z] = S.points[i];
    if (!onLevel(z)) continue;
    const zid = S.pointZone[i];
    const [a, b] = toPx(x, y);
    if (S.mode === "low") {
      ctx.globalAlpha = lowZones.has(zid) ? .9 : .18;
      ctx.fillStyle = lowZones.has(zid) ? "#ff3df5" : "#bbb";
    } else {
      const selected = (S.sel?.kind === "poly" && S.doc.polygons[S.sel.i]?.zone === zid) ||
        (S.sel?.kind === "place" && S.doc.places[S.sel.name]?.zone === zid);
      ctx.globalAlpha = S.mode === "jumps" ? .2 : selected ? .95 : S.sel ? .18 : .4;
      ctx.fillStyle = colour(zid);
    }
    ctx.fillRect(a - r, b - r, 2 * r, 2 * r);
  }
  ctx.globalAlpha = 1;
  if (S.mode !== "jumps") drawZones();
  if (S.mode === "jumps") drawJumps();
  if (S.drawing) {
    ctx.strokeStyle = "#fff"; ctx.lineWidth = 2 / S.view.k; ctx.setLineDash([6 / S.view.k, 4 / S.view.k]);
    ctx.beginPath();
    S.drawing.forEach(([x, y], i) => { const [a, b] = toPx(x, y); i ? ctx.lineTo(a, b) : ctx.moveTo(a, b); });
    if (S.hover) { const [a, b] = toPx(...S.hover); ctx.lineTo(a, b); }
    ctx.stroke(); ctx.setLineDash([]);
    for (const [x, y] of S.drawing) handle(...toPx(x, y), "#fff");
  }
}
function handle(a, b, fill) {
  const s = 5 / S.view.k;
  ctx.fillStyle = fill; ctx.strokeStyle = "#000"; ctx.lineWidth = 1.5 / S.view.k;
  ctx.fillRect(a - s, b - s, 2 * s, 2 * s); ctx.strokeRect(a - s, b - s, 2 * s, 2 * s);
}
function drawZones() {
  S.doc.polygons.forEach((p, i) => {
    const sel = S.mode === "zones" && S.sel?.kind === "poly" && S.sel.i === i;
    const here = polyOnLevel(p);
    ctx.globalAlpha = here ? 1 : .25;
    ctx.strokeStyle = colour(p.zone); ctx.lineWidth = (sel ? 3 : 1.5) / S.view.k;
    ctx.beginPath();
    p.polygon.forEach(([x, y], j) => { const [a, b] = toPx(x, y); j ? ctx.lineTo(a, b) : ctx.moveTo(a, b); });
    ctx.closePath(); ctx.stroke();
    if (sel) { ctx.fillStyle = colour(p.zone); ctx.globalAlpha = .15; ctx.fill(); ctx.globalAlpha = 1; }
    const c = p.polygon.reduce((s, [x, y]) => [s[0] + x / p.polygon.length, s[1] + y / p.polygon.length], [0, 0]);
    const [a, b] = toPx(...c);
    ctx.globalAlpha = here ? 1 : .35;
    ctx.font = `${12 / S.view.k}px system-ui`; ctx.textAlign = "center";
    ctx.lineWidth = 3 / S.view.k; ctx.strokeStyle = "#000"; ctx.strokeText(p.name, a, b);
    ctx.fillStyle = "#fff"; ctx.fillText(p.name, a, b); ctx.textAlign = "start";
    if (sel) for (const [x, y] of p.polygon) handle(...toPx(x, y), colour(p.zone));
    ctx.globalAlpha = 1;
  });
}
function drawJumps() {
  S.spots.forEach((s, i) => {
    const [a, b] = toPx(s.takeoff[0], s.takeoff[1]), [c, d] = toPx(s.landing[0], s.landing[1]);
    const sel = S.sel?.i === i;
    ctx.globalAlpha = onLevel(s.takeoff[2]) || onLevel(s.landing[2]) ? 1 : .3;
    ctx.strokeStyle = sel ? "#fff36b" : "#3cf"; ctx.lineWidth = (sel ? 3 : 2) / S.view.k;
    ctx.beginPath(); ctx.moveTo(a, b); ctx.lineTo(c, d); ctx.stroke();
    const ang = Math.atan2(d - b, c - a), h = 8 / S.view.k;
    ctx.beginPath(); ctx.moveTo(c, d);
    ctx.lineTo(c - h * Math.cos(ang - .5), d - h * Math.sin(ang - .5));
    ctx.lineTo(c - h * Math.cos(ang + .5), d - h * Math.sin(ang + .5)); ctx.closePath();
    ctx.fillStyle = ctx.strokeStyle; ctx.fill();
    ctx.beginPath(); ctx.arc(a, b, 9 / S.view.k, 0, 2 * Math.PI); ctx.fillStyle = sel ? "#fff36b" : "#3cf"; ctx.fill();
    ctx.fillStyle = "#000"; ctx.font = `bold ${10 / S.view.k}px system-ui`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(String(i + 1), a, b); ctx.textAlign = "start"; ctx.textBaseline = "alphabetic";
    if (sel) { handle(a, b, "#fff36b"); handle(c, d, "#fff36b"); }
    ctx.globalAlpha = 1;
  });
}

// --- mouse -----------------------------------------------------------------------------------------------------------------
const near = (px, py, a, b, d = 8) => Math.hypot(px - a, py - b) <= d / S.view.k;
function zoneAt(px, py) {  // the zone of the nearest shown position, or of a drawn outline under the mouse
  const [x, y] = toWorld(px, py);
  for (let i = 0; i < S.doc.polygons.length; i++) {
    const p = S.doc.polygons[i];
    if (polyOnLevel(p) && inPoly(x, y, p.polygon)) return { kind: "poly", i };
  }
  let best = null, bd = 10 / S.view.k;
  for (let i = 0; i < S.points.length; i++) {
    const [qx, qy, qz] = S.points[i];
    if (!onLevel(qz)) continue;
    const [a, b] = toPx(qx, qy), d = Math.hypot(a - px, b - py);
    if (d < bd) { bd = d; best = i; }
  }
  if (best == null) return null;
  const zid = S.pointZone[best];
  const pi = S.doc.polygons.findIndex((p) => p.zone === zid);
  if (pi >= 0) return { kind: "poly", i: pi };
  const name = Object.keys(S.doc.places).find((k) => S.doc.places[k].zone === zid);
  return name ? { kind: "place", name } : null;
}
canvas.addEventListener("contextmenu", (e) => e.preventDefault());
canvas.addEventListener("mousedown", (e) => {
  if (!S.info) return;
  const [px, py] = eventPx(e);
  if (e.button === 1 || e.button === 2 && !(S.mode === "zones" && S.sel?.kind === "poly")) {
    S.drag = { pan: true, sx: e.clientX, sy: e.clientY, ox: S.view.ox, oy: S.view.oy }; return;
  }
  if (S.mode === "zones") {
    if (S.drawing) {
      const [x, y] = toWorld(px, py);
      const [a, b] = S.drawing.length ? toPx(...S.drawing[0]) : [NaN, NaN];
      if (S.drawing.length >= 3 && near(px, py, a, b)) return finishDrawing();
      S.drawing.push([Math.round(x), Math.round(y)]); draw(); return;
    }
    if (S.sel?.kind === "poly") {
      const p = S.doc.polygons[S.sel.i];
      const j = p.polygon.findIndex(([x, y]) => near(px, py, ...toPx(x, y)));
      if (j >= 0 && e.button === 2) { if (p.polygon.length > 3) change("zones", () => p.polygon.splice(j, 1)); return; }
      if (j >= 0) { S.drag = { corner: j, before: { state: snapshot(), dirty: { ...S.dirty } } }; return; }
      if (e.shiftKey) {  // add a corner on the nearest edge
        const [x, y] = toWorld(px, py);
        let bi = 0, bd = Infinity;
        p.polygon.forEach(([x1, y1], k) => {
          const [x2, y2] = p.polygon[(k + 1) % p.polygon.length];
          const t = Math.max(0, Math.min(1, ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / ((x2 - x1) ** 2 + (y2 - y1) ** 2 || 1)));
          const d = Math.hypot(x - (x1 + t * (x2 - x1)), y - (y1 + t * (y2 - y1)));
          if (d < bd) { bd = d; bi = k; }
        });
        change("zones", () => p.polygon.splice(bi + 1, 0, [Math.round(x), Math.round(y)]));
        return;
      }
      if (e.button === 2) { S.drag = { pan: true, sx: e.clientX, sy: e.clientY, ox: S.view.ox, oy: S.view.oy }; return; }
    }
    S.sel = zoneAt(px, py); S.drag = { pan: true, sx: e.clientX, sy: e.clientY, ox: S.view.ox, oy: S.view.oy, click: true };
    refresh(); return;
  }
  if (S.mode === "jumps") {
    if (S.sel) {
      const s = S.spots[S.sel.i];
      for (const end of ["takeoff", "landing"]) {
        if (near(px, py, ...toPx(s[end][0], s[end][1]))) { S.drag = { end, before: { state: snapshot(), dirty: { ...S.dirty } } }; return; }
      }
    }
    const i = S.spots.findIndex((s) => near(px, py, ...toPx(s.takeoff[0], s.takeoff[1]), 10));
    S.sel = i >= 0 ? { i } : null;
    S.drag = { pan: true, sx: e.clientX, sy: e.clientY, ox: S.view.ox, oy: S.view.oy };
    refresh(); return;
  }
  if (S.mode === "low") {
    const hit = zoneAt(px, py);
    if (!hit) return;
    const zid = hit.kind === "poly" ? S.doc.polygons[hit.i].zone : S.doc.places[hit.name].zone;
    change("low", () => {
      const k = S.low.findIndex((s) => s.zone === zid);
      if (k >= 0) S.low.splice(k, 1); else S.low.push({ zone: zid, why: "" });
    });
  }
});
window.addEventListener("mousemove", (e) => {
  if (!S.info) return;
  const [px, py] = eventPx(e);
  if (S.drawing) { S.hover = toWorld(px, py); draw(); }
  const d = S.drag;
  if (!d) return;
  if (d.pan) {
    const r = canvas.getBoundingClientRect(), f = 1024 / r.width / S.view.k;
    S.view.ox = d.ox - (e.clientX - d.sx) * f; S.view.oy = d.oy - (e.clientY - d.sy) * f;
    if (Math.abs(e.clientX - d.sx) + Math.abs(e.clientY - d.sy) > 3) d.click = false;
    clampView(); draw(); return;
  }
  const [x, y] = toWorld(px, py).map(Math.round);
  if (d.corner != null) { S.doc.polygons[S.sel.i].polygon[d.corner] = [x, y]; d.moved = true; draw(); }
  if (d.end) { const s = S.spots[S.sel.i]; s[d.end] = [x, y, s[d.end][2]]; d.moved = true; draw(); }
});
window.addEventListener("mouseup", () => {
  const d = S.drag; S.drag = null;
  if (!d || !d.moved) return;
  S.undo.push(d.before);
  S.dirty[d.corner != null ? "zones" : "jumps"] = true;
  if (d.corner != null) assignPoints();
  refresh();
});
canvas.addEventListener("wheel", (e) => {
  e.preventDefault();
  const [px, py] = eventPx(e);
  const k = Math.min(8, Math.max(1, S.view.k * (e.deltaY < 0 ? 1.2 : 1 / 1.2)));
  const r = canvas.getBoundingClientRect();
  const sx = (e.clientX - r.left) * 1024 / r.width, sy = (e.clientY - r.top) * 1024 / r.height;
  S.view = { k, ox: px - sx / k, oy: py - sy / k };
  clampView(); draw();
}, { passive: false });
canvas.addEventListener("dblclick", () => { if (S.drawing && S.drawing.length >= 3) finishDrawing(); });
function clampView() {
  const span = 1024 - 1024 / S.view.k;
  S.view.ox = Math.min(Math.max(S.view.ox, 0), span); S.view.oy = Math.min(Math.max(S.view.oy, 0), span);
}

// --- zone actions --------------------------------------------------------------------------------------------------------
function pointsInside(pts, zr) {
  const out = [];
  for (let i = 0; i < S.points.length; i++) {
    const [x, y, z, pi] = S.points[i];
    if ((!zr || (z >= zr[0] && z <= zr[1])) && (zr || onLevel(z)) && inPoly(x, y, pts)) out.push([z, S.places[pi]]);
  }
  return out;
}
function slug(name) {
  let base = name.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 36) || "zone";
  const used = new Set([...S.doc.polygons.map((p) => p.zone), ...Object.values(S.doc.places).map((p) => p.zone)]);
  let id = base, n = 2;
  while (used.has(id)) id = `${base}_${n++}`;
  return id;
}
const PLAYER_HEIGHT = 72;  // a standing player in game units, to make heights easier to picture
const BIN = 16;
function heightsInside(pts) {  // every stored position inside the outline, on any floor: [z, place]
  const out = [];
  for (const [x, y, z, pi] of S.points) if (inPoly(x, y, pts)) out.push([z, S.places[pi]]);
  return out;
}
function floors(pts) {
  // Floors are heights where many players stood: runs of busy 16-unit height bands (jumps and falls are thin).
  const inside = heightsInside(pts);
  if (!inside.length) return [];
  const bins = new Map();
  for (const [z] of inside) { const b = Math.floor(z / BIN); bins.set(b, (bins.get(b) || 0) + 1); }
  const busy = Math.max(2, inside.length * .01);
  const keys = [...bins.keys()].filter((b) => bins.get(b) >= busy).sort((a, b) => a - b);
  const runs = [];
  for (const b of keys) {
    const last = runs[runs.length - 1];
    if (last && b - last.hi <= 2) last.hi = b; else runs.push({ lo: b, hi: b });
  }
  const out = runs.map((r) => {
    const here = inside.filter(([z]) => z >= r.lo * BIN && z < (r.hi + 1) * BIN);
    const counts = new Map();
    for (const [, p] of here) if (p) counts.set(p, (counts.get(p) || 0) + 1);
    const places = [...counts].sort((a, b) => b[1] - a[1]).filter(([, c]) => c >= here.length * .05).map(([p]) => p);
    const zs = here.map(([z]) => z).sort((a, b) => a - b);
    return { lo: zs[0], hi: zs[zs.length - 1], stand: zs[Math.floor(zs.length / 2)], n: here.length, places };
  });
  out.forEach((f, i) => {  // the range a floor gets: a little below, a player height above, never into the next floor
    const below = out[i - 1], above = out[i + 1];
    f.range = [
      Math.round(below ? Math.max(f.lo - 40, (below.hi + f.lo) / 2) : f.lo - 40),
      Math.round(above ? Math.min(f.hi + PLAYER_HEIGHT, (f.hi + above.lo) / 2) : f.hi + PLAYER_HEIGHT),
    ];
  });
  return out;
}
function floorLabel(f, all) {
  const i = all.indexOf(f);
  const names = f.places.map((p) => S.doc.places[p]?.name || p).join(", ") || "no place name";
  const rel = i === 0 ? (all.length > 1 ? "lowest floor" : "the only floor") :
    `${Math.round((f.stand - all[0].stand) / PLAYER_HEIGHT * 2) / 2} player heights above the lowest`;
  return `${names}: ${rel} (${f.n} positions)`;
}
function fromFloors(pts, chosen) {  // height range, places and area for the chosen floors
  const z = [Math.min(...chosen.map((f) => f.range[0])), Math.max(...chosen.map((f) => f.range[1]))];
  const counts = new Map();
  for (const f of chosen) for (const p of f.places) counts.set(p, (counts.get(p) || 0) + f.n);
  const within = [...counts.keys()].filter((p) => S.doc.places[p]);
  const areas = new Map();
  for (const p of within) { const a = S.doc.places[p]?.area; if (a) areas.set(a, (areas.get(a) || 0) + counts.get(p)); }
  return { z, within, area: [...areas].sort((a, b) => b[1] - a[1])[0]?.[0], n: chosen.reduce((s, f) => s + f.n, 0) };
}
async function pickFloor(pts, title) {
  const fl = floors(pts);
  if (fl.length <= 1) return fl;
  const buttons = [...fl].reverse().map((f) => ({ label: floorLabel(f, fl), value: [f] }));
  buttons.push({ label: "All of them", value: fl }, { label: "Cancel", value: null });
  return dialog(`<h3>${esc(title)}</h3><p>Players stood at ${fl.length} different heights inside this outline (top one first).
    Which one is this zone?</p>`, buttons);
}
function suggest(pts) {  // height range, places and area from the stored positions inside an outline
  const inside = pointsInside(pts);
  if (!inside.length) return { z: [S.info.lower_below != null && lowerLevel() ? -1000 : -500, lowerLevel() ? S.info.lower_below : 500], within: [], area: undefined, n: 0 };
  const zs = inside.map(([z]) => z).sort((a, b) => a - b);
  const q = (f) => zs[Math.min(zs.length - 1, Math.floor(f * zs.length))];
  const counts = new Map();
  for (const [, p] of inside) if (p) counts.set(p, (counts.get(p) || 0) + 1);
  const within = [...counts].filter(([, c]) => c >= inside.length * .05).sort((a, b) => b[1] - a[1]).map(([p]) => p).filter((p) => S.doc.places[p]);
  const areas = new Map();
  for (const p of within) { const a = S.doc.places[p]?.area; if (a) areas.set(a, (areas.get(a) || 0) + counts.get(p)); }
  const area = [...areas].sort((a, b) => b[1] - a[1])[0]?.[0];
  return { z: [Math.round(q(.01) - 40), Math.round(q(.99) + 60)], within, area, n: inside.length };
}
function startDrawing() { S.drawing = []; S.sel = null; hint(); refresh(); }
async function finishDrawing() {
  const pts = S.drawing; S.drawing = null; S.hover = null;
  draw();
  const name = await askName();
  if (!name) { hint(); draw(); return; }
  const fl = await pickFloor(pts, `Which floor is "${name}" on?`);
  if (fl === null) { hint(); draw(); return; }
  const sg = fl.length ? fromFloors(pts, fl) : suggest(pts);
  change("zones", () => {
    S.doc.polygons.unshift({ zone: slug(name.trim()), name: name.trim(), area: sg.area, within: sg.within, z: sg.z, polygon: pts });
    S.sel = { kind: "poly", i: 0 };
  });
  status(`new zone from ${sg.n} stored positions inside it: height ${sg.z[0]} to ${sg.z[1]}, refines ${sg.within.join(", ") || "any place"}`);
  hint();
}
async function askName() {
  const ok = await dialog(`<h3>New zone</h3><label>Name (the callout)<input type="text" id="newname" maxlength="40"
    style="width:100%;margin-top:4px"></label>`, [{ label: "Add zone", value: true, primary: true }, { label: "Cancel", value: false }],
    () => $("newname").focus());
  return ok ? $("newname").value.trim() : "";
}
function hint() {
  const t = {
    zones: S.drawing ? "Click the corners of the new zone; click the first corner, double-click or press Enter to finish; Esc cancels."
      : "Click a zone to edit it. Selected zone: drag corners, Shift+click an edge to add a corner, right-click a corner to remove it. Wheel zooms, right-drag pans.",
    jumps: "Click a numbered spot to edit it; drag its ends to move the takeoff or landing. Wheel zooms, right-drag pans.",
    low: "Click a zone to mark it as low contrast (pink) or unmark it. Add the reason in the list.",
  }[S.mode];
  $("hint").textContent = t;
}

// --- side panel ------------------------------------------------------------------------------------------------------------
function panel() {
  const p = $("panel");
  if (!S.doc) { p.innerHTML = ""; return; }
  if (S.mode === "zones") p.innerHTML = zonesPanel();
  else if (S.mode === "jumps") p.innerHTML = jumpsPanel();
  else p.innerHTML = lowPanel();
  wire(p);
}
function heightView(z) {
  // A side view: how many stored positions inside the outline were at each height, the zone's range as a band.
  const fl = floors(z.polygon), inside = heightsInside(z.polygon);
  if (!inside.length) return `<p class="note">No stored positions inside this outline yet, so there is no side view.</p>`;
  const bins = new Map();
  for (const [h] of inside) { const b = Math.floor(h / BIN); bins.set(b, (bins.get(b) || 0) + 1); }
  const zs = inside.map(([h]) => h);
  const top = Math.max(...zs, z.z[1]) + 40, bottom = Math.min(...zs, z.z[0]) - 40;
  const H = 220, W = 300, L = 4;
  const y = (h) => ((top - Math.max(Math.min(h, top), bottom)) / (top - bottom)) * H;
  const max = Math.max(...bins.values());
  let bars = "";
  for (const [b, c] of bins) {
    const h0 = b * BIN, mid = h0 + BIN / 2, on = mid >= z.z[0] && mid <= z.z[1];
    bars += `<rect x="${L}" y="${y(h0 + BIN)}" width="${Math.max(2, (c / max) * (W - L - 8))}" height="${Math.max(1, y(h0) - y(h0 + BIN) - .5)}"
      fill="${on ? colour(z.zone) : "#5b616b"}"><title>${c} positions at height ${h0}</title></rect>`;
  }
  const chips = [...fl].reverse().map((f) => `<button class="floor${f.range[0] >= z.z[0] - 1 && f.range[1] <= z.z[1] + 1 ? " on" : ""}" data-floor="${fl.indexOf(f)}">${esc(floorLabel(f, fl))}</button>`).join("");
  return `<label>Height: which floor this zone covers</label>
    <p class="note">Each bar is how many players stood at that height inside the outline (higher bars = higher floors).
    The zone covers the band; drag its top or bottom edge, or pick a floor below.</p>
    <svg id="hview" viewBox="0 0 ${W} ${H}" width="100%" data-top="${top}" data-bottom="${bottom}" role="img" aria-label="Side view of heights inside the zone">
      <rect id="hband" x="0" y="${y(z.z[1])}" width="${W}" height="${Math.max(2, y(z.z[0]) - y(z.z[1]))}" fill="${colour(z.zone)}" opacity=".18"/>
      ${bars}
      ${fl.map((f) => `<text x="${W - 4}" y="${y(f.stand) - 3}" text-anchor="end" font-size="11" fill="#cfd3da">${esc(f.places.map((pl) => S.doc.places[pl]?.name || pl).slice(0, 2).join(", "))}</text>`).join("")}
      <line id="htop" class="hedge" x1="0" x2="${W}" y1="${y(z.z[1])}" y2="${y(z.z[1])}" stroke="#fff" stroke-width="3"><title>top of the zone: drag</title></line>
      <line id="hbot" class="hedge" x1="0" x2="${W}" y1="${y(z.z[0])}" y2="${y(z.z[0])}" stroke="#fff" stroke-width="3"><title>bottom of the zone: drag</title></line>
    </svg>
    <div class="floors">${chips}${fl.length > 1 ? `<button class="floor" data-floor="all">All floors</button>` : ""}</div>`;
}
function wireHeight(p) {
  const svg = p.querySelector("#hview");
  if (!svg) return;
  const z = S.doc.polygons[S.sel.i], fl = floors(z.polygon);
  const top = Number(svg.dataset.top), bottom = Number(svg.dataset.bottom), H = 220;
  const toH = (e) => { const r = svg.getBoundingClientRect(); return top - ((e.clientY - r.top) / r.height) * (top - bottom); };
  const ys = (h) => ((top - h) / (top - bottom)) * H;
  let edge = null, range = null;
  svg.onpointerdown = (e) => {
    const h = toH(e);
    edge = Math.abs(h - z.z[1]) < Math.abs(h - z.z[0]) ? 1 : 0;
    range = [...z.z];
    svg.setPointerCapture(e.pointerId);
  };
  svg.onpointermove = (e) => {
    if (edge === null) return;
    range[edge] = Math.round(toH(e));
    if (range[0] > range[1] - 8) range[edge] = edge ? range[0] + 8 : range[1] - 8;
    svg.querySelector(edge ? "#htop" : "#hbot").setAttribute("y1", ys(range[edge]));
    svg.querySelector(edge ? "#htop" : "#hbot").setAttribute("y2", ys(range[edge]));
    svg.querySelector("#hband").setAttribute("y", ys(range[1]));
    svg.querySelector("#hband").setAttribute("height", Math.max(2, ys(range[0]) - ys(range[1])));
  };
  svg.onpointerup = () => {
    if (edge === null) return;
    const r = range; edge = null;
    if (r[0] !== z.z[0] || r[1] !== z.z[1]) change("zones", () => { z.z = r; });
  };
  p.querySelectorAll("[data-floor]").forEach((b) => b.onclick = () => {
    const chosen = b.dataset.floor === "all" ? fl : [fl[Number(b.dataset.floor)]];
    const sg = fromFloors(z.polygon, chosen);
    change("zones", () => { z.z = sg.z; z.within = sg.within; if (!z.area && sg.area) z.area = sg.area; });
    status(`height and places from ${sg.n} stored positions on ${chosen.length > 1 ? "every floor" : "that floor"}`);
  });
}
function areaList() { return `<datalist id="areas">${allAreas().map((a) => `<option value="${esc(a)}">`).join("")}</datalist>`; }
function zonesPanel() {
  let h = `<div class="btns"><button data-act="new">New zone</button><button data-act="preview" ${S.dirty.zones ? "" : "disabled"}>Preview zone changes</button></div>`;
  if (S.sel?.kind === "poly") {
    const z = S.doc.polygons[S.sel.i];
    const places = Object.keys(S.doc.places).sort();
    h += `<h3><span class="sw" style="display:inline-block;background:${colour(z.zone)}"></span> ${esc(z.name)} <span class="muted">(drawn zone, id ${esc(z.zone)})</span></h3>
      <label>Name<input type="text" data-f="name" value="${esc(z.name)}" maxlength="40"></label>
      <label>Area (for team habits)<input type="text" data-f="area" list="areas" value="${esc(z.area || "")}"></label>${areaList()}
      ${heightView(z)}
      <details class="exact"><summary>Exact heights (game units)</summary>
      <div class="row"><input type="number" aria-label="lowest height" data-f="z0" value="${z.z[0]}"><input type="number" aria-label="highest height" data-f="z1" value="${z.z[1]}"></div></details>
      <label>Only where the game's place is (none = everywhere)</label>
      <div class="places">${places.map((pl) => `<label><input type="checkbox" data-within="${esc(pl)}" ${z.within?.includes(pl) ? "checked" : ""}> ${esc(S.doc.places[pl].name)} <span class="muted">${esc(pl)}</span></label>`).join("")}</div>
      <p class="note">Checked first: ${S.sel.i + 1} of ${S.doc.polygons.length}. A position goes to the first drawn zone it fits, then to its game place.</p>
      <div class="btns"><button data-act="up" ${S.sel.i ? "" : "disabled"}>Check earlier</button><button data-act="down" ${S.sel.i < S.doc.polygons.length - 1 ? "" : "disabled"}>Check later</button>
      <button data-act="delete" class="danger">Delete zone</button></div>`;
  } else if (S.sel?.kind === "place") {
    const pl = S.doc.places[S.sel.name];
    h += `<h3><span class="sw" style="display:inline-block;background:${colour(pl.zone)}"></span> ${esc(pl.name)} <span class="muted">(game place ${esc(S.sel.name)}, id ${esc(pl.zone)})</span></h3>
      <label>Name<input type="text" data-p="name" value="${esc(pl.name)}" maxlength="40"></label>
      <label>Area (for team habits)<input type="text" data-p="area" list="areas" value="${esc(pl.area || "")}"></label>${areaList()}
      <p class="note">A game place's outline comes from the map itself. To split it into callouts, draw zones inside it.</p>`;
  } else {
    h += `<p class="note">Click a zone on the map or in the list.</p>`;
  }
  h += `<h3>Drawn zones (checked in this order)</h3><ul>${S.doc.polygons.map((p, i) =>
    `<li class="item${S.sel?.kind === "poly" && S.sel.i === i ? " on" : ""}" data-poly="${i}"><span class="sw" style="background:${colour(p.zone)}"></span>${esc(p.name)} <span class="muted">${esc(p.area || "")}</span></li>`).join("")}</ul>`;
  h += `<h3>Game places</h3><ul>${Object.entries(S.doc.places).map(([k, p]) =>
    `<li class="item${S.sel?.kind === "place" && S.sel.name === k ? " on" : ""}" data-place="${esc(k)}"><span class="sw" style="background:${colour(p.zone)}"></span>${esc(p.name)} <span class="muted">${esc(p.area || "")}</span></li>`).join("")}</ul>`;
  return h;
}
function jumpsPanel() {
  if (!S.jumpVersion) return `<p class="note">No jump spots file for this map yet. Draft one with <code>stratmax jumps discover</code>.</p>`;
  let h = "";
  if (S.sel) {
    const s = S.spots[S.sel.i];
    const kinds = ["jump", "boost", "ladder"];
    const extra = kinds.includes(s.kind) ? "" : `<option value="${esc(s.kind)}" selected>${esc(s.kind)} (draft)</option>`;
    h += `<h3>Spot ${S.sel.i + 1} <span class="muted">(${esc(s.id)}, ${s.climbs_seen ?? "?"} climbs seen)</span></h3>
      <label>Name<input type="text" data-j="name" value="${esc(s.name)}" maxlength="60"></label>
      <label>Purpose<input type="text" data-j="purpose" value="${esc(s.purpose || "")}" maxlength="200" placeholder="e.g. boost onto Hut roof"></label>
      <label>Kind<select data-j="kind">${extra}${kinds.map((k) => `<option${k === s.kind ? " selected" : ""}>${k}</option>`).join("")}</select></label>
      <p class="note">Takeoff ${s.takeoff.map(Math.round).join(", ")}; landing ${s.landing.map(Math.round).join(", ")} (height kept when dragged).</p>
      <div class="btns"><button data-act="jdelete" class="danger">Delete spot</button></div>`;
  } else h += `<p class="note">Click a numbered spot on the map or in the list.</p>`;
  h += `<h3>Jump spots</h3><ul>${S.spots.map((s, i) =>
    `<li class="item${S.sel?.i === i ? " on" : ""}" data-spot="${i}"><b>${i + 1}</b> ${esc(s.name)} <span class="muted">${esc(s.purpose || "")}</span></li>`).join("")}</ul>`;
  return h;
}
function lowPanel() {
  return `<h3>Low-contrast spots</h3><p class="note">Used by the vision check to compare fights there with fights elsewhere.</p>` +
    (S.low.length ? `<ul>${S.low.map((s, i) => `<li><b>${esc(zoneName(s.zone))}</b> <span class="muted">${esc(s.zone)}</span>
      <input type="text" data-why="${i}" value="${esc(s.why || "")}" placeholder="why (optional)" aria-label="why it is hard to see" maxlength="200">
      <button data-unmark="${i}">Unmark</button></li>`).join("")}</ul>` : `<p class="note">None marked. Click zones on the map.</p>`);
}
function wire(p) {
  wireHeight(p);
  p.querySelectorAll("[data-act]").forEach((b) => b.onclick = () => act(b.dataset.act));
  p.querySelectorAll("[data-poly]").forEach((li) => li.onclick = () => { S.sel = { kind: "poly", i: Number(li.dataset.poly) }; refresh(); });
  p.querySelectorAll("[data-place]").forEach((li) => li.onclick = () => { S.sel = { kind: "place", name: li.dataset.place }; refresh(); });
  p.querySelectorAll("[data-spot]").forEach((li) => li.onclick = () => { S.sel = { i: Number(li.dataset.spot) }; refresh(); });
  p.querySelectorAll("[data-f]").forEach((inp) => inp.onchange = () => change("zones", () => {
    const z = S.doc.polygons[S.sel.i], v = inp.value.trim();
    if (inp.dataset.f === "name") { if (v) z.name = v; }
    else if (inp.dataset.f === "area") { if (v) z.area = v; else delete z.area; }
    else if (inp.dataset.f === "z0") z.z[0] = Number(v);
    else z.z[1] = Number(v);
  }));
  p.querySelectorAll("[data-within]").forEach((cb) => cb.onchange = () => change("zones", () => {
    const z = S.doc.polygons[S.sel.i], w = new Set(z.within || []);
    cb.checked ? w.add(cb.dataset.within) : w.delete(cb.dataset.within);
    z.within = [...w];
  }));
  p.querySelectorAll("[data-p]").forEach((inp) => inp.onchange = () => change("zones", () => {
    const pl = S.doc.places[S.sel.name], v = inp.value.trim();
    if (inp.dataset.p === "name") { if (v) pl.name = v; }
    else if (v) pl.area = v; else delete pl.area;
  }));
  p.querySelectorAll("[data-j]").forEach((inp) => inp.onchange = () => change("jumps", () => {
    const s = S.spots[S.sel.i], v = inp.value.trim();
    if (inp.dataset.j === "name") { if (v) s.name = v; } else s[inp.dataset.j] = v;
  }));
  p.querySelectorAll("[data-why]").forEach((inp) => inp.onchange = () => change("low", () => { S.low[Number(inp.dataset.why)].why = inp.value.trim(); }));
  p.querySelectorAll("[data-unmark]").forEach((b) => b.onclick = () => change("low", () => S.low.splice(Number(b.dataset.unmark), 1)));
}
function act(a) {
  const i = S.sel?.i;
  if (a === "new") return startDrawing();
  if (a === "preview") return preview(false);
  if (a === "up" || a === "down") {
    const j = a === "up" ? i - 1 : i + 1;
    change("zones", () => { const p = S.doc.polygons; [p[i], p[j]] = [p[j], p[i]]; S.sel = { kind: "poly", i: j }; });
  }
  if (a === "delete" && confirm(`Delete the zone "${S.doc.polygons[i].name}"? Its positions go back to their game place.`)) {
    change("zones", () => { S.doc.polygons.splice(i, 1); S.sel = null; });
  }
  if (a === "jdelete" && confirm(`Delete jump spot ${i + 1} (${S.spots[i].name})?`)) {
    change("jumps", () => { S.spots.splice(i, 1); S.sel = null; });
  }
}

// --- preview and saving ------------------------------------------------------------------------------------------------------
function dialog(html, buttons, onOpen) {
  const d = $("dialog");
  d.innerHTML = `<div class="box" role="dialog" aria-modal="true">${html}<div class="btns">${buttons.map((b, i) => `<button data-i="${i}" class="${b.primary ? "primary" : ""}">${esc(b.label)}</button>`).join("")}</div></div>`;
  d.hidden = false;
  if (onOpen) onOpen(); else d.querySelector("button")?.focus();
  return new Promise((ok) => {
    const done = (v) => { d.hidden = true; d.onkeydown = null; ok(v); };
    d.querySelectorAll("button").forEach((b) => b.onclick = () => done(buttons[Number(b.dataset.i)].value));
    d.onkeydown = (e) => {  // Enter picks the first button, Esc the last
      if (e.key === "Enter") { e.preventDefault(); done(buttons[0].value); }
      if (e.key === "Escape") { e.preventDefault(); done(buttons[buttons.length - 1].value); }
    };
  });
}
async function preview(forSave) {
  status("checking the stored positions...");
  let res;
  try { res = await api(`/api/editor/${S.map}/zones/preview`, { doc: S.doc }); }
  catch (e) { status(e.message, true); await dialog(`<h3>Can't use these zones</h3><p>${esc(e.message)}</p>`, [{ label: "OK" }]); return false; }
  status("");
  const rows = res.moves.map((m) => `<tr><td>${esc(m.from ?? "no zone")}</td><td>to ${esc(m.to ?? "no zone")}</td><td class="n">${m.positions}</td></tr>`).join("");
  const html = `<h3>Zone changes</h3><p>${res.changed.toLocaleString()} of ${res.positions.toLocaleString()} stored positions
    (${(res.share * 100).toFixed(1)}%) would be in a different zone.</p>${rows ? `<table>${rows}</table>` : ""}
    <p class="note">${esc(res.note || "")}. Saving writes a new dated zone file; the old one stays. Reports use the new
    zones for every match, and positioning tables are rebuilt the next time they are needed.</p>`;
  return dialog(html, forSave ? [{ label: "Save zones", value: true, primary: true }, { label: "Cancel", value: false }] : [{ label: "OK", value: false }]);
}
async function save() {
  try {
    if (S.dirty.zones) {
      if (!(await preview(true))) return;
      const r = await api(`/api/editor/${S.map}/zones`, { doc: S.doc, base_version: S.zoneVersion });
      S.zoneVersion = r.version; S.zoneFile = r.file.split("/").pop(); S.dirty.zones = false;
      status(`zones saved to ${r.file}`);
    }
    if (S.dirty.jumps) {
      const r = await api(`/api/editor/${S.map}/jumps`, { spots: S.spots, base_version: S.jumpVersion });
      S.dirty.jumps = false; status(`jump spots saved to ${r.file}`);
    }
    if (S.dirty.low) {
      const r = await api(`/api/editor/${S.map}/low_contrast`, { spots: S.low });
      S.dirty.low = false; status(`low-contrast spots saved to ${r.file}`);
    }
    S.undo = [];
    refresh();
    status("saved");
  } catch (e) { status(e.message, true); }
}

// --- controls ------------------------------------------------------------------------------------------------------------------
$("modes").querySelectorAll("button").forEach((b) => b.onclick = () => {
  S.mode = b.dataset.mode; S.sel = null; S.drawing = null;
  $("modes").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
  hint(); refresh();
});
$("map").onchange = () => loadMap($("map").value);
$("levelbox").querySelectorAll("button").forEach((b) => b.onclick = () => setLevel(b.dataset.level));
$("undo").onclick = undo;
$("save").onclick = save;
// --- import and export of zone files (D-123) ------------------------------------------------------------------------
$("zexport").onclick = () => {
  if (S.dirty.zones && !confirm("Export the saved zone file? Your unsaved zone changes are not in it (save first to include them).")) return;
  location.href = `/api/editor/${encodeURIComponent(S.map)}/zones/export`;
};
$("zimport").onclick = () => {
  if (S.dirty.zones && !confirm("Importing replaces the zones you are editing (unsaved changes too; Undo brings them back). Go on?")) return;
  $("zfile").value = "";
  $("zfile").click();
};
$("zfile").onchange = async () => {
  const f = $("zfile").files[0];
  if (!f) return;
  if (f.size > 1_000_000) { status("That file is larger than 1 MB: not a zone file.", true); return; }
  try {
    status("Reading the zone file...");
    const res = await api(`/api/editor/${encodeURIComponent(S.map)}/zones/import`, { text: await f.text() });
    if (S.mode !== "zones") $("modes").querySelector('[data-mode="zones"]').click();
    change("zones", () => { S.doc = res.doc; S.sel = null; S.drawing = null; });
    const pv = res.preview;
    status(`Imported ${res.zones} drawn zones and ${res.places} place names from ${f.name}. Not saved yet: check them on the map, then Save changes.` +
      (pv && pv.positions ? ` ${Math.round((pv.share || 0) * 100)} % of stored positions would change zone.` : ""));
  } catch (e) { status(`Import failed: ${e.message}`, true); }
};
document.addEventListener("keydown", (e) => {
  if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT" || !$("dialog").hidden) return;
  if ((e.ctrlKey || e.metaKey) && e.key === "z") { e.preventDefault(); undo(); }
  if (e.key === "Escape" && S.drawing) { S.drawing = null; hint(); draw(); }
  if (e.key === "Enter" && S.drawing?.length >= 3) finishDrawing();
  if (e.target.tagName === "TEXTAREA" || e.ctrlKey || e.metaKey || e.altKey || $("levelbox").hidden) return;
  if (e.key === "u" || e.key === "U") setLevel("upper");
  if (e.key === "l" || e.key === "L") setLevel("lower");
});
window.addEventListener("beforeunload", (e) => { if (S.dirty.zones || S.dirty.jumps || S.dirty.low) e.preventDefault(); });

hint();
loadMap(new URLSearchParams(location.search).get("map") || "de_nuke").catch((e) => status(e.message, true));
