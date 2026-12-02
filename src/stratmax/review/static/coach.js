// StratMax review page, Phase 9d (D-106): drawings on rounds, playlists and GIF clips.
// Runs after review.js and uses its `state`, `ctx`, `canvas`, `api`, `esc`, `toPx`, `openMatch`, `openRound`,
// `seekSeconds`, `play`, `stop` and `draw`. Changes are sent with the page's token (only this server's pages have it).
"use strict";

const TOKEN = document.querySelector('meta[name="stratmax-token"]').content;
const SHAPE_COLOURS = { yellow: "#ffd60a", white: "#f5f5f5", red: "#ff4646", cyan: "#3cdce6", green: "#5adc6e", magenta: "#eb5aeb" };
const coach = {
  drawings: [], tool: null, colour: "yellow", draft: null, editing: null, current: null, mouse: null,
  pl: null, plIndex: -1, plAuto: false, plAdvancing: false,
};

async function post(path, body) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "content-type": "application/json", "x-stratmax-token": TOKEN },
    body: JSON.stringify(body),
  });
  const out = await r.json();
  if (!r.ok) throw new Error(out.error || r.statusText);
  return out;
}
const nowTick = () => (state.playing ? state.playhead : state.round.frames.tick[Math.max(0, Math.min(state.idx, state.round.frames.tick.length - 1))]);
const nowSeconds = () => (nowTick() - state.round.ticks.freeze_end) / state.round.tick_rate;
const secToTick = (s) => Math.round(state.round.ticks.freeze_end + s * state.round.tick_rate);
const fmt = (s) => (s == null ? "" : `${s.toFixed(1)} s`);

// --- drawings ---------------------------------------------------------------------------------------------------------
function toGame(px, py) { const m = state.mapInfo; return [px * m.scale + m.pos_x, m.pos_y - py * m.scale]; }
function canvasXY(e) {
  const r = canvas.getBoundingClientRect(), side = Math.min(r.width, r.height);
  const left = r.left + (r.width - side) / 2, top = r.top + (r.height - side) / 2;
  const v = state.view || { x: 0, y: 0, size: 1024 };  // the replay can be zoomed (12e)
  return [v.x + ((e.clientX - left) * v.size) / side, v.y + ((e.clientY - top) * v.size) / side];
}

function drawShape(s, alpha, preview) {
  const pts = s.points.map(([x, y]) => toPx(x, y));
  if (preview) pts.push(preview);
  const c = SHAPE_COLOURS[s.colour] || SHAPE_COLOURS.yellow;
  ctx.globalAlpha = alpha; ctx.strokeStyle = c; ctx.fillStyle = c; ctx.lineWidth = 4; ctx.lineJoin = "round"; ctx.lineCap = "round";
  if (s.kind === "line" || s.kind === "arrow" || s.kind === "zone") {
    ctx.beginPath();
    pts.forEach(([a, b], i) => (i ? ctx.lineTo(a, b) : ctx.moveTo(a, b)));
    if (s.kind === "zone" && pts.length > 2) {
      ctx.closePath(); ctx.save(); ctx.globalAlpha = alpha * 0.22; ctx.fill(); ctx.restore();
    }
    ctx.stroke();
    if (s.kind === "arrow" && pts.length > 1) {
      const [x1, y1] = pts[pts.length - 2], [x2, y2] = pts[pts.length - 1], ang = Math.atan2(y2 - y1, x2 - x1);
      ctx.beginPath(); ctx.moveTo(x2, y2);
      ctx.lineTo(x2 - 22 * Math.cos(ang - 0.45), y2 - 22 * Math.sin(ang - 0.45));
      ctx.lineTo(x2 - 22 * Math.cos(ang + 0.45), y2 - 22 * Math.sin(ang + 0.45));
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

window.drawCoach = function (tick) {
  const r = state.round;
  for (const d of coach.drawings) {
    if (coach.editing === d.id) continue;
    const from = d.from_tick ?? r.ticks.start, to = d.to_tick ?? r.ticks.last;
    if (tick < from || tick > to) continue;
    for (const s of d.shapes) drawShape(s, s.level === state.level || !state.mapInfo.has_lower ? 0.95 : 0.3);
  }
  if (coach.draft) {
    for (const s of coach.draft) drawShape(s, 0.95);
    if (coach.current) drawShape(coach.current, 0.95, coach.mouse);
  }
  playlistTick(tick);
};

function listDrawings() {
  const r = state.round;
  $("drawings").innerHTML = coach.drawings.map((d) => {
    const when = d.from_s == null && d.to_s == null ? "whole round" : `${fmt(d.from_s) || "start"} to ${fmt(d.to_s) || "end"}`;
    return `<li data-id="${d.id}"><b>${esc(d.title || "untitled")}</b> <span class="muted">${d.shapes.length} shapes, ${esc(when)}` +
      `${d.author === "ai" ? ", by the AI" : ""}</span><span class="dbtns"><button data-act="go">Show</button>` +
      `<button data-act="edit">Edit</button><button data-act="del">Delete</button></span></li>`;
  }).join("") || '<li class="muted">none yet: pick Arrow, Line, Zone or Text under the map</li>';
  for (const li of $("drawings").querySelectorAll("li[data-id]")) {
    const d = coach.drawings.find((x) => x.id === Number(li.dataset.id));
    li.querySelector('[data-act="go"]').onclick = () => { stop(); seekSeconds(d.from_s ?? 0); };
    li.querySelector('[data-act="edit"]').onclick = () => startEdit(d);
    li.querySelector('[data-act="del"]').onclick = async () => {
      if (!confirm(`Delete the drawing "${d.title || "untitled"}"?`)) return;
      try { const res = await post(`/api/drawings/${encodeURIComponent(r.match_id)}/${r.round}/delete`, { id: d.id }); await loadDrawings(); info(`Deleted drawing ${res.deleted}.`); }
      catch (e) { info(e.message); }
    };
  }
}

async function loadDrawings() {
  const r = state.round;
  coach.drawings = (await api(`/api/drawings/${encodeURIComponent(r.match_id)}/${r.round}`)).drawings;
  listDrawings();
  draw();
}

function info(text) { $("dinfo").textContent = text; }

function setTool(tool) {
  if (coach.current) finishShape();
  coach.tool = coach.tool === tool ? null : tool;
  document.querySelectorAll("#drawbar .tools button").forEach((b) => b.classList.toggle("on", b.dataset.tool === coach.tool));
  if (coach.tool && !coach.draft) coach.draft = [];
  canvas.style.cursor = coach.tool ? "crosshair" : "";
  info(coach.tool ? hint(coach.tool) : "");
  if (coach.tool) stop();
}
const hint = (t) => ({
  arrow: "Click points; double-click or Enter to finish the arrow. Esc drops it.",
  line: "Click points; double-click or Enter to finish the line. Esc drops it.",
  zone: "Click the corners; double-click or Enter to close the zone. Esc drops it.",
  text: "Click where the label goes.",
})[t];

function finishShape() {
  const s = coach.current;
  coach.current = null;
  if (!s) return;
  const need = s.kind === "zone" ? 3 : 2;
  if (s.points.length >= need) coach.draft.push(s);
  draw();
}

function startEdit(d) {
  coach.editing = d.id;
  coach.draft = d.shapes.map((s) => ({ ...s, points: s.points.map((p) => [...p]) }));
  $("dtitle").value = d.title || "";
  $("dwhen").value = d.from_tick == null && d.to_tick == null ? "round" : $("dwhen").value;
  if (d.from_s != null) { stop(); seekSeconds(d.from_s); }
  info(`Editing "${d.title || "untitled"}": add shapes, Undo removes the last one, then Save.`);
  draw();
}

function cancelDraft() {
  coach.draft = null; coach.current = null; coach.editing = null; coach.tool = null;
  document.querySelectorAll("#drawbar .tools button").forEach((b) => b.classList.remove("on"));
  canvas.style.cursor = ""; $("dtitle").value = ""; info("");
  draw();
}

async function saveDraft() {
  if (coach.current) finishShape();
  if (!coach.draft || !coach.draft.length) { info("Nothing drawn yet."); return; }
  const r = state.round, when = $("dwhen").value;
  const old = coach.editing != null ? coach.drawings.find((d) => d.id === coach.editing) : null;
  let from_tick = null, to_tick = null;
  if (when !== "round") {
    const keep = old && old.from_tick != null && Math.abs(old.from_tick - nowTick()) < r.tick_rate;  // still at its start
    from_tick = keep ? old.from_tick : Math.round(nowTick());
    to_tick = from_tick + Math.round(Number(when) * r.tick_rate);
  }
  try {
    await post(`/api/drawings/${encodeURIComponent(r.match_id)}/${r.round}`, {
      id: coach.editing, title: $("dtitle").value, from_tick, to_tick, shapes: coach.draft,
    });
    cancelDraft();
    await loadDrawings();
    info("Saved.");
  } catch (e) { info(e.message); }
}

canvas.addEventListener("click", (e) => {
  if (!coach.tool || !state.round) return;
  const [px, py] = canvasXY(e), pt = toGame(px, py).map((v) => Math.round(v * 10) / 10);
  const level = state.level;
  if (coach.tool === "text") {
    const text = prompt("Label text:");
    if (text && text.trim()) coach.draft.push({ kind: "text", points: [pt], colour: coach.colour, level, text: text.trim().slice(0, 200) });
    draw();
    return;
  }
  if (!coach.current) coach.current = { kind: coach.tool, points: [], colour: coach.colour, level };
  const last = coach.current.points[coach.current.points.length - 1];
  if (!last || Math.hypot(last[0] - pt[0], last[1] - pt[1]) > 1) coach.current.points.push(pt);
  draw();
});
canvas.addEventListener("dblclick", (e) => { if (coach.tool && coach.current) { e.preventDefault(); finishShape(); } });
canvas.addEventListener("mousemove", (e) => {
  if (!coach.current) return;
  coach.mouse = canvasXY(e);
  if (!state.playing) draw();
});
document.addEventListener("keydown", (e) => {
  if (e.target.matches("input:not([type=range]):not([type=checkbox]), textarea, select")) return;
  if (!coach.tool && !coach.draft) return;
  if (e.key === "Enter") { e.preventDefault(); finishShape(); }
  if (e.key === "Escape") { if (coach.current) { coach.current = null; draw(); } else cancelDraft(); }
  if ((e.ctrlKey || e.metaKey) && e.key === "z") { e.preventDefault(); undoShape(); }
});
function undoShape() {
  if (coach.current && coach.current.points.length) coach.current.points.pop();
  else if (coach.draft && coach.draft.length) coach.draft.pop();
  draw();
}

// toolbar
document.querySelectorAll("#drawbar .tools button").forEach((b) => (b.onclick = () => setTool(b.dataset.tool)));
$("drawbar").querySelector(".swatches").innerHTML = Object.entries(SHAPE_COLOURS)
  .map(([k, c]) => `<button data-colour="${k}" title="${k}" style="background:${c}"${k === coach.colour ? ' class="on"' : ""}></button>`).join("");
$("drawbar").querySelectorAll(".swatches button").forEach((b) => (b.onclick = () => {
  coach.colour = b.dataset.colour;
  $("drawbar").querySelectorAll(".swatches button").forEach((x) => x.classList.toggle("on", x === b));
  if (coach.current) { coach.current.colour = coach.colour; draw(); }
}));
$("dundo").onclick = undoShape;
$("dsave").onclick = saveDraft;
$("dcancel").onclick = cancelDraft;

// --- playlists ---------------------------------------------------------------------------------------------------------
function plInfo(text) { $("plinfo").textContent = text; }

async function loadPlaylists(select) {
  const { playlists } = await api("/api/playlists");
  const sel = $("plsel");
  sel.innerHTML = '<option value="">none</option>' + playlists.map((p) =>
    `<option value="${p.id}">${esc(p.name)} (${p.items})${p.made_by === "ai" ? " - by the AI" : ""}</option>`).join("");
  if (select != null) sel.value = String(select);
  await openPlaylist(sel.value ? Number(sel.value) : null);
}

async function openPlaylist(id) {
  coach.pl = id ? await api(`/api/playlists/${id}`) : null;
  coach.plIndex = -1; coach.plAuto = false;
  listItems();
}

function listItems() {
  const pl = coach.pl;
  $("plitems").innerHTML = pl ? pl.items.map((it, i) => {
    const range = it.from_s == null ? "whole round" : `${fmt(it.from_s)} to ${fmt(it.to_s)}`;
    return `<li data-i="${i}" class="${i === coach.plIndex ? "on" : ""}${it.missing ? " gone" : ""}" title="${esc(it.comment || "")}">` +
      `<span>${i + 1}. ${esc(it.map ? it.map.replace("de_", "") : "?")} r${it.round} <span class="muted">${esc(range)}</span>` +
      `${it.drawings ? ' <span class="badge" title="has drawings">&#9998;</span>' : ""}` +
      `${it.comment ? `<br><span class="muted cm">${esc(it.comment)}</span>` : ""}</span>` +
      `<span class="ibtns"><button data-act="up" title="Earlier">&#9650;</button><button data-act="down" title="Later">&#9660;</button>` +
      `<button data-act="rm" title="Remove">&#10005;</button></span></li>`;
  }).join("") : "";
  plInfo(pl ? `${pl.items.length} items${pl.made_by === "ai" ? ", made by the AI" : ""}${pl.description ? ". " + pl.description : ""}` : "");
  for (const li of $("plitems").children) {
    const i = Number(li.dataset.i), it = pl.items[i];
    li.onclick = (e) => { if (!e.target.closest("button")) { coach.plAuto = false; playItem(i); } };
    li.querySelector('[data-act="up"]').onclick = () => changeItems("move", { seq: it.seq, delta: -1 });
    li.querySelector('[data-act="down"]').onclick = () => changeItems("move", { seq: it.seq, delta: 1 });
    li.querySelector('[data-act="rm"]').onclick = () => changeItems("remove", { seq: it.seq });
  }
}

async function changeItems(what, body) {
  try { coach.pl = await post(`/api/playlists/${coach.pl.id}/${what}`, body); listItems(); await loadPlaylistsKeep(); }
  catch (e) { plInfo(e.message); }
}
async function loadPlaylistsKeep() {  // refresh the counts in the dropdown without reopening the list
  const id = coach.pl?.id;
  const { playlists } = await api("/api/playlists");
  $("plsel").innerHTML = '<option value="">none</option>' + playlists.map((p) =>
    `<option value="${p.id}">${esc(p.name)} (${p.items})${p.made_by === "ai" ? " - by the AI" : ""}</option>`).join("");
  $("plsel").value = id ? String(id) : "";
}

async function playItem(i) {
  const pl = coach.pl;
  if (!pl || i < 0 || i >= pl.items.length) { coach.plAuto = false; return; }
  const it = pl.items[i];
  if (it.missing) { plInfo(`Item ${i + 1}: its match is no longer stored.`); return playItem(i + 1); }
  coach.plIndex = i;
  listItems();
  const at = it.from_s ?? 0;
  if (state.match && state.match.match_id === it.match_id) await openRound(it.round, at);
  else { $("match").value = it.match_id; await openMatch(it.match_id, it.round, at); }
  plInfo(`Item ${i + 1} of ${pl.items.length}${it.comment ? ": " + it.comment : ""}`);
  if (coach.plAuto) play();
}

function playlistTick(tick) {
  if (!coach.pl || !coach.plAuto || coach.plIndex < 0 || coach.plAdvancing) return;
  const it = coach.pl.items[coach.plIndex], r = state.round;
  if (!it || r.match_id !== it.match_id || r.round !== it.round) return;
  const end = it.to_tick ?? r.frames.tick[r.frames.tick.length - 1];
  if (tick >= end) {
    coach.plAdvancing = true;
    stop();
    setTimeout(async () => { await playItem(coach.plIndex + 1); coach.plAdvancing = false; }, 800);
  }
}

$("plsel").onchange = () => openPlaylist($("plsel").value ? Number($("plsel").value) : null);
$("plplay").onclick = () => { if (!coach.pl || !coach.pl.items.length) return; coach.plAuto = true; playItem(coach.plIndex >= 0 ? coach.plIndex : 0); };
$("plnext").onclick = () => playItem(coach.plIndex + 1);
$("plprev").onclick = () => playItem(Math.max(coach.plIndex - 1, 0));
$("plnew").onclick = async () => {
  const name = prompt("Name of the new playlist:");
  if (!name || !name.trim()) return;
  try { const p = await post("/api/playlists", { name: name.trim() }); await loadPlaylists(p.id); }
  catch (e) { plInfo(e.message); }
};
$("pldelete").onclick = async () => {
  if (!coach.pl || !confirm(`Delete the playlist "${coach.pl.name}"? Its rounds and drawings stay.`)) return;
  try { await post(`/api/playlists/${coach.pl.id}/delete`, {}); await loadPlaylists(); }
  catch (e) { plInfo(e.message); }
};
async function addToPlaylist(moment) {
  if (!coach.pl) { plInfo("Pick a playlist or make a new one first."); return; }
  const r = state.round, body = { match: r.match_id, round: r.round };
  if (moment) { const s = nowSeconds(); body.from_tick = secToTick(s - 5); body.to_tick = secToTick(s + 10); }
  const comment = prompt("Comment (optional):") ?? null;
  if (comment === null) return;
  body.comment = comment;
  try { coach.pl = await post(`/api/playlists/${coach.pl.id}/add`, body); listItems(); await loadPlaylistsKeep(); }
  catch (e) { plInfo(e.message); }
}
$("pladdround").onclick = () => addToPlaylist(false);
$("pladdmoment").onclick = () => addToPlaylist(true);

// --- clips -------------------------------------------------------------------------------------------------------------
function clipAroundNow() {
  const s = nowSeconds();
  $("cfrom").value = Math.round((s - 5) * 2) / 2;
  $("cto").value = Math.round((s + 10) * 2) / 2;
}
$("cnow").onclick = clipAroundNow;
$("cexport").onclick = async () => {
  const r = state.round;
  if (!r) return;
  const from = Number($("cfrom").value), to = Number($("cto").value);
  if (!Number.isFinite(from) || !Number.isFinite(to)) { $("cinfo").textContent = "Give the start and end in seconds."; return; }
  $("cinfo").textContent = "Drawing the clip...";
  $("cexport").disabled = true;
  try {
    const c = await post("/api/clips", {
      match: r.match_id, round: r.round, from_tick: secToTick(from), to_tick: secToTick(to),
      level: state.mapInfo.has_lower ? state.level : null, drawings: $("cdraw").checked, size: Number($("csize").value),
    });
    $("cinfo").innerHTML = `<a href="${esc(c.url)}" target="_blank">Open the clip</a> (${c.seconds} s, ` +
      `${(c.bytes / 1e6).toFixed(1)} MB${c.drawings ? `, ${c.drawings} drawings` : ""})<br><span class="muted">${esc(c.file)}</span>`;
  } catch (e) { $("cinfo").textContent = e.message; }
  $("cexport").disabled = false;
};

// --- playbook (D-107) -------------------------------------------------------------------------------------------------
async function playbookRound(r) {
  const teams = state.match.teams;
  const keep = $("pbteam").value;
  $("pbteam").innerHTML = ["my team", teams.A, teams.B].map((t) => `<option value="${esc(t)}">${esc(t)}</option>`).join("");
  if (keep && [...$("pbteam").options].some((o) => o.value === keep)) $("pbteam").value = keep;
  try {
    const { plays } = await api(`/api/playbook?map=${encodeURIComponent(r.map)}`);
    $("pbplay").innerHTML = plays.map((p) => `<option value="${esc(p.id)}">${esc(p.name)} (${esc(p.side)})</option>`).join("") ||
      '<option value="">no plays on this map yet</option>';
  } catch (e) { $("pbinfo").textContent = e.message; }
}
$("pbmake").onclick = async () => {
  const r = state.round, name = $("pbname").value.trim();
  if (!name) { $("pbinfo").textContent = "Give the play a name."; return; }
  $("pbinfo").textContent = "Saving...";
  try {
    const res = await post("/api/playbook/from_round", { match: r.match_id, round: r.round, name, team: $("pbteam").value, times: $("pbtimes").value });
    const p = res.play;
    $("pbinfo").innerHTML = `Saved "${esc(p.name)}" (${esc(res.made_from.team)}, ${esc(p.side)}): ${p.slots.length} slots, ` +
      `${p.utility.length} grenades${p.target_site ? ", site " + esc(p.target_site) : ""}. ` +
      `<a href="/playbook?map=${esc(p.map)}&play=${encodeURIComponent(p.id)}" target="_blank">Open it</a>`;
    await playbookRound(r);
  } catch (e) { $("pbinfo").textContent = e.message; }
};
$("pbexample").onclick = async () => {
  const r = state.round, id = $("pbplay").value;
  if (!id) return;
  try {
    const res = await post(`/api/playbook/${encodeURIComponent(r.map)}/${encodeURIComponent(id)}/example`, { match: r.match_id, round: r.round });
    $("pbinfo").innerHTML = `Added as example ${res.play.examples.length} of "${esc(res.play.name)}". Suggested "in place within": ` +
      `${res.spread.suggested_distance} units (now ${res.spread.current_distance}).`;
  } catch (e) { $("pbinfo").textContent = e.message; }
};

// --- round changes ------------------------------------------------------------------------------------------------------
window.coachRound = async function (r) {
  if (coach.draft) cancelDraft();
  try { await loadDrawings(); } catch (e) { $("drawings").innerHTML = `<li class="muted">${esc(e.message)}</li>`; }
  playbookRound(r);
  if (!$("cfrom").value || coach.clipRound !== `${r.match_id}:${r.round}`) {
    coach.clipRound = `${r.match_id}:${r.round}`;
    const it = coach.pl?.items[coach.plIndex];
    if (it && it.match_id === r.match_id && it.round === r.round && it.from_s != null) {
      $("cfrom").value = it.from_s; $("cto").value = it.to_s;
    } else { $("cfrom").value = 0; $("cto").value = 15; }
  }
};

(async () => {
  try {
    const want = new URLSearchParams(location.search).get("playlist");
    await window.pageReady;  // the first match is open; then the playlist takes over
    await loadPlaylists(want ? Number(want) : null);
    if (want && coach.pl) playItem(0);
  } catch (e) { plInfo(e.message); }
})();
