// StratMax review page (Phase 9a): match and round lists, a 2D replay on the radar with a time slider.
"use strict";

const $ = (id) => document.getElementById(id);
const canvas = $("map"), ctx = canvas.getContext("2d");
const COLOURS = { T: "#eca028", CT: "#3caae6" };
// Grenades by type: colour and the letter drawn on the grenade while it flies.
const NADES = {
  flashbang: { colour: "#ffffff", letter: "F", name: "flash" },
  smoke: { colour: "#b9c2cc", letter: "S", name: "smoke" },
  he: { colour: "#ff4d4d", letter: "H", name: "HE" },
  molotov: { colour: "#ff8a1f", letter: "M", name: "molotov" },
  incendiary: { colour: "#ff8a1f", letter: "M", name: "incendiary" },
  decoy: { colour: "#8a8f98", letter: "D", name: "decoy" },
};
const FLASH_POP_S = 0.6;  // how long the burst of a flash that went off stays on the map
const FEED_S = 5;  // how long a kill stays in the feed on the map

// Kill-feed symbols, drawn for StratMax (CS2's own icons are Valve's artwork and are not copied).
const svg = (body, title) => `<svg class="ico" viewBox="0 0 16 16" aria-label="${title}"><title>${title}</title>${body}</svg>`;
const ICONS = {
  headshot: svg('<circle cx="8" cy="6" r="4.2" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M2.5 15c.8-3 3-4.2 5.5-4.2s4.7 1.2 5.5 4.2" fill="none" stroke="currentColor" stroke-width="1.6"/><circle cx="8" cy="6" r="1.3" fill="#ff5a5a"/>', "headshot"),
  wallbang: svg('<path d="M6 1v14M6 5H1M6 10H1M6 3.2h0" stroke="currentColor" stroke-width="1.6" fill="none"/><path d="M1 8h14M11.5 4.5 15 8l-3.5 3.5" stroke="currentColor" stroke-width="1.6" fill="none"/>', "wallbang (through a wall)"),
  smoke: svg('<circle cx="5" cy="9.5" r="3.3" fill="currentColor" opacity=".85"/><circle cx="9.5" cy="7" r="4" fill="currentColor" opacity=".85"/><circle cx="12" cy="10.5" r="2.8" fill="currentColor" opacity=".85"/>', "through smoke"),
  noscope: svg('<circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M8 1.5v4M8 10.5v4M1.5 8h4M10.5 8h4" stroke="currentColor" stroke-width="1.3"/><path d="M2 14 14 2" stroke="#ff5a5a" stroke-width="1.8"/>', "no-scope"),
  blind: svg('<path d="M1 8c2-3.3 4.4-5 7-5s5 1.7 7 5c-2 3.3-4.4 5-7 5s-5-1.7-7-5z" fill="none" stroke="currentColor" stroke-width="1.5"/><circle cx="8" cy="8" r="2.2" fill="currentColor"/><path d="M2 14 14 2" stroke="#fff36b" stroke-width="1.8"/>', "attacker was blind"),
  air: svg('<path d="M2 14h12" stroke="currentColor" stroke-width="1.4" opacity=".6"/><path d="M8 11V2.5M4.5 6 8 2.5 11.5 6" stroke="currentColor" stroke-width="1.7" fill="none"/>', "attacker was in the air"),
  flash: svg('<path d="M8 .8 9.6 6.4 15.2 8 9.6 9.6 8 15.2 6.4 9.6.8 8 6.4 6.4z" fill="#fff36b"/>', "flash assist"),
};
// Short names on the loadout chips
const CHIP = { "Flashbang": "Flash", "Smoke Grenade": "Smoke", "HE Grenade": "HE", "Incendiary": "Incendiary" };
const state = { match: null, round: null, map: null, img: { upper: null, lower: null }, idx: 0, playing: false, speed: 1, level: "upper" };
const BOMB = "C4";  // the loadout label of the bomb (config/weapon_names.yaml)
const BOMB_COLOUR = "#ff2b2b";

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

// --- match and round lists ------------------------------------------------------------------------------------------
async function loadMatches() {
  const { matches } = await api("/api/matches");
  const sel = $("match");
  sel.innerHTML = matches.map((m) => {
    const tags = (m.scopes || []).join(", ");
    return `<option value="${esc(m.match_id)}">${esc(m.map)} ${esc(m.team_a)} ${m.score_a}-${m.score_b} ${esc(m.team_b)}` +
      ` (${esc(m.match_type)}${tags ? ", " + esc(tags) : ""}, ${esc((m.played_at || "").slice(0, 10))})</option>`;
  }).join("");
  const want = new URLSearchParams(location.search);
  if (want.get("match")) sel.value = want.get("match");
  sel.onchange = () => openMatch(sel.value);
  if (sel.value) await openMatch(sel.value, Number(want.get("round")) || null, Number(want.get("t")));
}

async function openMatch(mid, round, at) {
  const m = await api(`/api/match/${encodeURIComponent(mid)}`);
  state.match = m;
  $("matchinfo").textContent = `${m.teams.A} vs ${m.teams.B} on ${m.map}`;
  if (state.map !== m.map) {
    state.map = m.map;
    state.mapInfo = await api(`/api/map/${m.map}`);
    state.img.upper = await loadImage(`/api/radar/${m.map}`);
    state.img.lower = state.mapInfo.has_lower ? await loadImage(`/api/radar/${m.map}?lower=1`) : null;
    $("levelbox").hidden = !state.mapInfo.has_lower;
  }
  $("rounds").innerHTML = m.rounds.map((r, i) => {  // the round strip: the colour is the side that won the round
    const side = r.winner_side === "CT" || r.winner_side === "T" ? r.winner_side : "none";
    const half = i > 0 && m.rounds[i - 1].ct !== r.ct ? " half" : "";
    const tip = `Round ${r.round}${r.cs2_round && r.cs2_round !== r.round ? ` (CS2 ${r.cs2_round})` : ""}: ` +
      `${r.winner ? `won by ${r.winner} (${r.winner_side}, ${r.reason})` : "no winner"}; score before ${r.score_before[0]}-${r.score_before[1]}`;
    return `<button data-r="${r.round}" class="${side}${half}" title="${esc(tip)}" role="listitem">${r.round}</button>`;
  }).join("");
  for (const li of $("rounds").children) li.onclick = () => openRound(Number(li.dataset.r));
  await openRound(round || m.rounds[0].round, at);
}

async function openRound(rn, at) {
  stop();
  $("roundhead").textContent = "Loading round " + rn + "...";
  let r;
  try { r = await api(`/api/round/${encodeURIComponent(state.match.match_id)}/${rn}`); }
  catch (e) { $("roundhead").textContent = e.message; return; }
  state.round = r;
  state.shown = null;
  state.feedKey = null;
  for (const li of $("rounds").children) li.classList.toggle("on", Number(li.dataset.r) === rn);
  const res = r.result;
  $("roundhead").innerHTML = `Round ${r.round}${r.cs2_round && r.cs2_round !== r.round ? ` (CS2 round ${r.cs2_round})` : ""}` +
    ` &middot; won by <span class="${esc(res.winner_side)}">${esc(res.winner)}</span> (${esc(String(res.reason || "").replaceAll("_", " "))})`;
  const mr = state.match.rounds.find((x) => x.round === rn) || { score_before: ["", ""] };
  const sideOf = (team) => (r.sides.CT === team ? "CT" : r.sides.T === team ? "T" : "");
  for (const [k, i] of [["A", 0], ["B", 1]]) {
    const team = state.match.teams[k];
    $(`name${k}`).textContent = team;
    $(`name${k}`).className = `tname ${sideOf(team)}`;
    $(`score${k}`).textContent = mr.score_before[i];
  }
  const n = r.frames.tick.length;
  $("slider").max = n - 1;
  history.replaceState(null, "", `?match=${r.match_id}&round=${r.round}`);
  drawMarks();
  listEvents();
  seekSeconds(Number.isFinite(at) ? at : 0);
  if (window.coachRound) await coachRound(r);
}

// --- time ---------------------------------------------------------------------------------------------------------------
const tickAt = (i) => state.round.frames.tick[Math.max(0, Math.min(i, state.round.frames.tick.length - 1))];
const secondsOf = (tick) => (tick - state.round.ticks.freeze_end) / state.round.tick_rate;
function indexOfTick(tick) {
  const t = state.round.frames.tick;
  let lo = 0, hi = t.length - 1;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (t[mid] < tick) lo = mid + 1; else hi = mid; }
  return lo;
}
function seekTick(tick) { state.idx = indexOfTick(tick); $("slider").value = state.idx; draw(); }
function seekSeconds(s) { seekTick(state.round.ticks.freeze_end + s * state.round.tick_rate); }
function clockText(tick) {
  const s = secondsOf(tick);
  if (s < 0) return `freeze ${(-s).toFixed(0)} s`;
  const left = Math.max(state.round.round_seconds - s, 0);
  return `${Math.floor(left / 60)}:${String(Math.floor(left % 60)).padStart(2, "0")}  (${s.toFixed(1)} s)`;
}

let last = 0;
function loop(now) {
  if (!state.playing) return;
  const dt = (now - last) / 1000; last = now;
  const fr = state.round.frames.tick;
  state.playhead += state.round.tick_rate * dt * state.speed;  // a running tick, so slow speeds still move
  if (state.playhead >= fr[fr.length - 1]) { state.idx = fr.length - 1; stop(); }
  else { const i = indexOfTick(state.playhead); state.idx = fr[i] > state.playhead ? Math.max(i - 1, 0) : i; }
  $("slider").value = state.idx;
  draw();
  requestAnimationFrame(loop);
}
function play() { if (!state.round) return; state.playhead = tickAt(state.idx); state.playing = true; $("play").textContent = "Pause"; last = performance.now(); requestAnimationFrame(loop); }
function stop() { state.playing = false; $("play").textContent = "Play"; }

// --- drawing ------------------------------------------------------------------------------------------------------------
function toPx(x, y) {
  const m = state.mapInfo;
  return [(x - m.pos_x) / m.scale, (m.pos_y - y) / m.scale];
}
function onShownLevel(z) {
  const m = state.mapInfo;
  if (m.lower_below == null) return true;
  return (state.level === "lower") === (z < m.lower_below);
}

function draw() {
  const r = state.round;
  if (!r) return;
  const tick = state.playing ? state.playhead : tickAt(state.idx);
  const img = state.level === "lower" && state.img.lower ? state.img.lower : state.img.upper;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = "#101215"; ctx.fillRect(0, 0, 1024, 1024);
  const v = state.view || { x: 0, y: 0, size: 1024 }, k = 1024 / v.size;  // zoom and pan (12e): radar pixels shown
  ctx.setTransform(k, 0, 0, k, -v.x * k, -v.y * k);
  ctx.drawImage(img, 0, 0, 1024, 1024);
  for (const u of r.utility) {
    if (u.kind === "throw") { drawThrow(u, tick); continue; }
    if (tick < u.from || tick > u.to) continue;
    const [a, b] = toPx(u.x, u.y);
    const here = onShownLevel(u.z) ? 1 : .35;
    const col = u.kind === "smoke" ? "#d8dde3" : "#ff6a1f";
    ctx.globalAlpha = .28 * here; ctx.fillStyle = col;
    ctx.beginPath(); ctx.arc(a, b, (u.kind === "smoke" ? 144 : 120) / state.mapInfo.scale, 0, 2 * Math.PI); ctx.fill();
    ctx.globalAlpha = .8 * here; ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.stroke();
    ctx.globalAlpha = 1; ctx.lineWidth = 1;
  }
  for (const k of r.kills) {
    if (k.tick > tick || k.x == null) continue;
    const [a, b] = toPx(k.x, k.y);
    ctx.strokeStyle = COLOURS[k.victim_side] || "#ccc"; ctx.lineWidth = 3; ctx.globalAlpha = onShownLevel(k.z) ? .9 : .3;
    ctx.beginPath(); ctx.moveTo(a - 6, b - 6); ctx.lineTo(a + 6, b + 6); ctx.moveTo(a + 6, b - 6); ctx.lineTo(a - 6, b + 6); ctx.stroke();
    ctx.globalAlpha = 1; ctx.lineWidth = 1;
  }
  const rows = [];
  const fr = r.frames.tick, i0 = Math.floor(state.idx);
  const i1 = Math.min(i0 + 1, fr.length - 1);
  const w = i1 > i0 ? Math.min(Math.max((tick - fr[i0]) / (fr[i1] - fr[i0]), 0), 1) : 0;
  for (const [sid, p] of Object.entries(r.players)) {
    const f = r.frames.players[sid]?.[i0];
    if (!f) continue;
    let [x, y, z, yaw, hp, alive] = f;
    const g = r.frames.players[sid][i1];
    if (alive && g && g[5]) {  // between two stored positions: draw where the player is now
      x += (g[0] - x) * w; y += (g[1] - y) * w; z += (g[2] - z) * w;
      yaw += (((g[3] - yaw + 540) % 360) - 180) * w;  // turn the short way round
    }
    rows.push({ sid, p, hp, alive, armor: f[6] || 0, money: f[7] });
    if (!alive) continue;
    const [a, b] = toPx(x, y);
    const blind = r.blinds.find((x) => x.victim === sid && tick >= x.tick && tick <= x.to);
    if (blind) {  // flashed: a white ring, dashed when a teammate threw it
      ctx.globalAlpha = onShownLevel(z) ? .95 : .35; ctx.strokeStyle = "#fff"; ctx.lineWidth = 3;
      if (blind.team_flash) ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.arc(a, b, 14, 0, 2 * Math.PI); ctx.stroke(); ctx.setLineDash([]);
    }
    const here = onShownLevel(z);
    if (carries(sid, tick)) {  // the bomb carrier: a red halo, a thick red ring and a C4 tag, so the bomb is easy to follow
      const k = here ? 1 : .45;
      ctx.globalAlpha = .35 * k; ctx.fillStyle = BOMB_COLOUR;
      ctx.beginPath(); ctx.arc(a, b, 26, 0, 2 * Math.PI); ctx.fill();
      ctx.globalAlpha = k; ctx.strokeStyle = BOMB_COLOUR; ctx.lineWidth = 5;
      ctx.beginPath(); ctx.arc(a, b, 17, 0, 2 * Math.PI); ctx.stroke();
      ctx.fillStyle = BOMB_COLOUR; ctx.fillRect(a - 40, b + 12, 30, 19);
      ctx.fillStyle = "#fff"; ctx.font = "bold 14px system-ui"; ctx.fillText(BOMB, a - 35, b + 27);
    }
    ctx.globalAlpha = here ? 1 : .35;
    const ang = -yaw * Math.PI / 180;  // a view cone: where the player looks (about 90 degrees wide)
    const cone = ctx.createRadialGradient(a, b, 6, a, b, 46);
    cone.addColorStop(0, COLOURS[p.side] + "aa"); cone.addColorStop(1, COLOURS[p.side] + "00");
    ctx.fillStyle = cone;
    ctx.beginPath(); ctx.moveTo(a, b); ctx.arc(a, b, 46, ang - 0.78, ang + 0.78); ctx.closePath(); ctx.fill();
    if (state.focus === sid) {  // picked from its card: a bright ring
      ctx.strokeStyle = "#fff"; ctx.lineWidth = 3; ctx.beginPath(); ctx.arc(a, b, 15, 0, 2 * Math.PI); ctx.stroke();
    }
    ctx.fillStyle = COLOURS[p.side]; ctx.strokeStyle = "#fff"; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.arc(a, b, 8, 0, 2 * Math.PI); ctx.fill(); ctx.stroke();
    ctx.fillStyle = "#fff"; ctx.font = "13px system-ui"; ctx.fillText(p.name || sid, a + 11, b - 9);
    ctx.globalAlpha = 1; ctx.lineWidth = 1;
  }
  if (window.drawCoach) drawCoach(tick);  // drawings and playlists (coach.js, D-106)
  $("clock").textContent = clockText(tick);
  $("bigclock").textContent = clockText(tick).split("  ")[0];
  drawFeed(tick);
  if (state.shown === i0) return;  // the side list only changes with the stored positions
  state.shown = i0;
  rows.sort((x, y) => (x.p.side + x.p.name).localeCompare(y.p.side + y.p.name));
  const ft = fr[i0];
  if (window.renderCards) { renderCards(rows, ft); for (const li of $("events").children) li.classList.toggle("past", Number(li.dataset.tick) > tick); return; }
  $("players").innerHTML = rows.map(({ sid, p, hp, alive, armor }) =>
    `<div class="pl${alive ? "" : " dead"}${alive && carries(sid, ft) ? " bomb" : ""}"><div class="plhead"><span class="${p.side}">${esc(p.side)}</span> <b>${esc(p.name)}</b>` +
    (alive && carries(sid, ft) ? '<span class="c4tag" title="carrying the bomb">C4</span>' : "") +
    `<span class="hpbox"><span class="hp" style="width:${Math.round(hp * .5)}px"></span> ${alive ? hp : "dead"}</span></div>` +
    (alive ? loadoutHtml(sid, ft, armor) : "") + "</div>").join("") +
    (Object.keys(r.loadouts).length ? "" : '<p class="muted">Loadouts are not stored for this match yet: run <code>stratmax add-loadouts</code>.</p>');
  for (const li of $("events").children) li.classList.toggle("past", Number(li.dataset.tick) > tick);
}

const sideName = (s) => ({ terrorist: "T", "counter-terrorist": "CT", t: "T", ct: "CT", T: "T", CT: "CT" })[s] || "";

function drawThrow(u, tick) {
  const n = NADES[u.type] || { colour: "#ccc", letter: "?", name: u.type };
  const popped = tick > u.to;
  if (tick < u.from || (popped && (u.type !== "flashbang" || tick > u.to + FLASH_POP_S * state.round.tick_rate))) return;
  const pts = u.path;
  const here = pts.findIndex((q) => q[3] >= tick);
  const upto = popped || here < 0 ? pts.length : here + 1;
  ctx.strokeStyle = COLOURS[sideName(u.side)] || n.colour; ctx.globalAlpha = popped ? .3 : .85; ctx.setLineDash([3, 5]); ctx.lineWidth = 2; ctx.beginPath();
  pts.slice(0, upto).forEach(([x, y], i) => { const [a, b] = toPx(x, y); i ? ctx.lineTo(a, b) : ctx.moveTo(a, b); });
  ctx.stroke(); ctx.setLineDash([]); ctx.lineWidth = 1;
  let [x, y, z] = pts[pts.length - 1];
  if (!popped && here > 0) {
    const [p0, p1] = [pts[here - 1], pts[here]];
    const k = p1[3] > p0[3] ? (tick - p0[3]) / (p1[3] - p0[3]) : 1;
    [x, y, z] = [p0[0] + (p1[0] - p0[0]) * k, p0[1] + (p1[1] - p0[1]) * k, p0[2] + (p1[2] - p0[2]) * k];
  }
  const [a, b] = toPx(x, y);
  ctx.globalAlpha = onShownLevel(z) ? 1 : .35;
  if (popped) {  // a flash going off: a white burst that fades
    const age = (tick - u.to) / (FLASH_POP_S * state.round.tick_rate);
    ctx.globalAlpha *= 1 - age;
    ctx.fillStyle = "#fff36b"; ctx.beginPath(); ctx.arc(a, b, 10 + 30 * age, 0, 2 * Math.PI); ctx.fill();
    ctx.strokeStyle = "#fff36b"; ctx.lineWidth = 3;
    for (let s = 0; s < 8; s++) {
      const t = s * Math.PI / 4, r0 = 12 + 30 * age, r1 = 22 + 40 * age;
      ctx.beginPath(); ctx.moveTo(a + r0 * Math.cos(t), b + r0 * Math.sin(t)); ctx.lineTo(a + r1 * Math.cos(t), b + r1 * Math.sin(t)); ctx.stroke();
    }
  } else {  // in flight: the grenade with its letter
    ctx.fillStyle = n.colour; ctx.strokeStyle = "#111"; ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.arc(a, b, 7, 0, 2 * Math.PI); ctx.fill(); ctx.stroke();
    ctx.fillStyle = "#111"; ctx.font = "bold 9px system-ui"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(n.letter, a, b + .5); ctx.textAlign = "start"; ctx.textBaseline = "alphabetic";
  }
  ctx.globalAlpha = 1; ctx.lineWidth = 1;
}

function feedRow(k) {
  const side = (s) => (s === "T" || s === "CT" ? s : "");
  let h = "";
  if (k.attacker) h += `<span class="${side(k.attacker_side)}">${esc(k.attacker)}</span>`;
  if (k.assister) h += ` <span class="plus">+</span> ${k.flash_assist ? ICONS.flash : ""}<span class="${side(k.assister_side)}">${esc(k.assister)}</span>`;
  h += " ";
  if (k.attacker_blind) h += ICONS.blind;
  if (k.in_air) h += ICONS.air;
  h += `<b class="weapon">${esc(k.weapon)}</b>`;
  if (k.noscope) h += ICONS.noscope;
  if (k.smoke) h += ICONS.smoke;
  if (k.wallbang) h += ICONS.wallbang;
  if (k.headshot) h += ICONS.headshot;
  return h + ` <span class="${side(k.victim_side)}">${esc(k.victim)}</span>`;
}

function drawFeed(tick) {
  const r = state.round, keep = FEED_S * r.tick_rate;
  const now = r.kills.filter((k) => k.tick <= tick && tick - k.tick <= keep).slice(-5);
  const key = now.map((k) => k.tick + k.victim).join("|");
  if (key === state.feedKey) return;
  state.feedKey = key;
  $("feed").innerHTML = now.map((k) => `<div class="feedrow">${feedRow(k)}</div>`).join("");
}

function placeFeed() {  // keep the map's kill feed at the top right of the drawn map
  const v = $("view").getBoundingClientRect(), c = canvas.getBoundingClientRect();
  $("feed").style.top = `${c.top - v.top + 8}px`;
  $("feed").style.right = `${v.right - c.right + 8}px`;
}
new ResizeObserver(placeFeed).observe(canvas);

function at(list, tick) {  // the last [tick, ...] entry at or before tick
  let found = null;
  for (const e of list || []) { if (e[0] > tick) break; found = e; }
  return found;
}

function carries(sid, tick) { return !!at(state.round.loadouts[sid], tick)?.[1].includes(BOMB); }

function loadoutHtml(sid, tick, armor) {
  const r = state.round, lo = at(r.loadouts[sid], tick), held = at(r.active[sid], tick)?.[1];
  if (!lo) return "";
  const [, items, helmet, kit] = lo;
  const counts = new Map();
  for (const it of items) counts.set(it, (counts.get(it) || 0) + 1);
  let h = "";
  for (const [it, n] of counts) {
    h += `<span class="chip${it === held ? " on" : ""}">${esc(CHIP[it] || it)}${n > 1 ? ` x${n}` : ""}</span>`;
  }
  const gear = [armor > 0 ? (helmet ? "armor + helmet" : "armor") : "", kit ? "kit" : ""].filter(Boolean).join(", ");
  return `<div class="loadout">${h}${gear ? `<span class="muted gear">${gear}</span>` : ""}</div>`;
}

function drawMarks(extra = []) {
  const r = state.round, fr = r.frames.tick, span = fr[fr.length - 1] - fr[0];
  const at = (tick) => `${Math.max(0, Math.min(100, ((tick - fr[0]) / span) * 100))}%`;
  const time = (tick) => clockText(tick).split("  ")[0];
  const ev = [
    ...r.kills.map((k) => ({ tick: k.tick, cls: `k${sideName(k.attacker_side)}`, text: `${time(k.tick)} ${k.attacker || "world"} killed ${k.victim} (${k.weapon})` })),
    ...r.bomb.filter((b) => b.event !== "plant started").map((b) => ({ tick: r.ticks.freeze_end + b.t * r.tick_rate, cls: b.event === "bomb defused" ? "bomb defuse" : "bomb", text: `${b.clock} ${b.event}${b.player ? " by " + b.player : ""}${b.site ? " at " + b.site : ""}` })),
    ...r.mistakes.map((m) => ({ tick: m.tick, cls: "mk", text: `${time(m.tick)} flagged: ${m.type.replaceAll("_", " ")} (${m.player})` })),
  ];
  $("marks").innerHTML = extra.map((d) => `<i class="drw" title="${esc(d.text)}" style="left:${at(d.from)};width:calc(${at(d.to)} - ${at(d.from)})" data-tick="${d.from}"></i>`).join("") +
    ev.map((e) => `<i class="${e.cls}" title="${esc(e.text)}" style="left:${at(e.tick)}" data-tick="${e.tick}"></i>`).join("");
  for (const i of $("marks").children) i.onclick = () => { stop(); seekTick(Number(i.dataset.tick) - (i.classList.contains("drw") ? 0 : 2 * r.tick_rate)); };
}

function listEvents() {
  const r = state.round;
  const ev = [
    ...r.kills.map((k) => ({ tick: k.tick, kill: true, text: `<span class="feedrow">${feedRow(k)}</span>` })),
    ...r.bomb.map((b) => ({ tick: r.ticks.freeze_end + b.t * r.tick_rate, text: `${esc(b.event)} <span class="muted">${esc(b.player)}${b.site ? " " + esc(b.site) : ""}</span>` })),
  ].sort((a, b) => a.tick - b.tick);
  $("events").innerHTML = ev.map((e) => `<li data-tick="${e.tick}"><span class="muted">${clockText(e.tick).split("  ")[0]}</span> ${e.text}</li>`).join("") ||
    '<li class="muted">nothing</li>';
  $("mistakes").innerHTML = r.mistakes.map((m) => `<li data-tick="${m.tick}"><b>${esc(m.type.replaceAll("_", " "))}</b> ${esc(m.player)}` +
    `<br><span class="muted">${esc(m.explanation)}</span></li>`).join("") || '<li class="muted">none in this round</li>';
  for (const li of [...$("events").children, ...$("mistakes").children]) {
    if (li.dataset.tick) li.onclick = () => { stop(); seekTick(Number(li.dataset.tick) - 2 * r.tick_rate); };
  }
}

// --- controls -----------------------------------------------------------------------------------------------------------
$("slider").oninput = (e) => { stop(); state.idx = Number(e.target.value); draw(); };
$("play").onclick = () => (state.playing ? stop() : play());
$("speed").onchange = (e) => { state.speed = Number(e.target.value); };
function setLevel(level) {  // the Upper floor / Lower floor buttons on the top bar
  state.level = level;
  $("levelbox").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.level === level));
  draw();
}
$("levelbox").querySelectorAll("button").forEach((b) => b.onclick = () => setLevel(b.dataset.level));
document.addEventListener("keydown", (e) => {
  if (e.target.matches("select, textarea, input:not([type=range]):not([type=checkbox])") || !state.round) return;
  if (e.code === "Space") { e.preventDefault(); state.playing ? stop() : play(); }
  if (e.code === "ArrowRight") { stop(); seekTick(tickAt(state.idx) + 2 * state.round.tick_rate); }
  if (e.code === "KeyU" && !$("levelbox").hidden) setLevel("upper");
  if (e.code === "KeyL" && !$("levelbox").hidden) setLevel("lower");
  if (e.code === "ArrowLeft") { stop(); seekTick(tickAt(state.idx) - 2 * state.round.tick_rate); }
});

window.pageReady = loadMatches().catch((e) => { $("roundhead").textContent = e.message; });
