// Teams pages (Phase 13, D-120): My Team (player cards, performance chart, match history) and The Ops (opponents).
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const words = (s) => esc(String(s ?? "").replaceAll("_", " "));
  const mapName = (m) => String(m || "").replace("de_", "").replace(/^./, (c) => c.toUpperCase());
  const token = (document.querySelector('meta[name="stratmax-token"]') || {}).content || "";
  const params = new URLSearchParams(location.search);
  const OPS = location.pathname === "/ops";
  let TAB = ["prep", "plays"].includes(params.get("tab")) ? params.get("tab") : "profile";
  const conf = (c) => (c ? `<span class="conf ${esc(c)}">${esc(c)}</span>` : "");
  const num = (v, unit = "") => (v == null ? "-" : `${v}${unit}`);

  async function get(url) {
    const r = await fetch(url);
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    return body;
  }
  async function tool(name, args) {
    const r = await fetch(`/api/tool/${encodeURIComponent(name)}`, {
      method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": token }, body: JSON.stringify(args),
    });
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    return body.result;
  }
  const initials = (n) => esc(String(n || "?").replace(/[^A-Za-z0-9]/g, "").slice(0, 2).toUpperCase() || "?");

  // --- My Team: cards ---------------------------------------------------------------------------------------------
  function select(name, options, value, sid) {
    return `<select data-edit="${name}" data-sid="${esc(sid)}" aria-label="${name}">` +
      (name === "role" ? `<option value=""${value ? "" : " selected"}>-</option>` : "") +
      options.map((o) => `<option value="${esc(o)}"${o === value ? " selected" : ""}>${words(o)}</option>`).join("") + "</select>";
  }

  function notesLine(n, name) {
    if (!n || !n.total) return '<span class="muted">No notes.</span>';
    const cats = Object.entries(n.by_category).map(([k, v]) => `${v} ${words(k)}`).join(", ");
    const latest = n.latest ? `<div class="latest">“${esc(n.latest.text)}” <span class="muted">${esc(n.latest.date || "")}, ${words(n.latest.category)}</span></div>` : "";
    return `<a href="/teams?o=notes&player=${encodeURIComponent(name)}">${n.total} note${n.total > 1 ? "s" : ""}</a> <span class="muted">(${cats}${n.private ? `; ${n.private} private` : ""})</span>${latest}`;
  }

  function card(c, data) {
    const s = c.stats;
    const stats = s ? `<dl class="mini">
        <dt>Matches</dt><dd>${s.matches}</dd><dt>Won</dt><dd>${num(s.win_pct, " %")}</dd>
        <dt>Rating</dt><dd>${num(s.sm_rating)}</dd><dt>K/D</dt><dd>${num(s.kd)}</dd><dt>ADR</dt><dd>${num(s.adr)}</dd>
        <dt>HS %</dt><dd>${num(s.headshot_pct)}</dd><dt>KAST</dt><dd>${num(s.kast_pct, " %")}</dd></dl>
        <div class="muted small">${s.rounds} rounds ${conf(s.confidence)}</div>`
      : '<p class="muted small">No rounds for your team stored yet.</p>';
    return `<div class="pcard" data-sid="${esc(c.steamid)}">
      <div class="top">
        <a class="ava" href="${esc(c.links.steam)}" target="_blank" rel="noopener" title="Steam profile"><span>${initials(c.name)}</span></a>
        <div class="who"><div class="name"><a href="/players?o=stats&player=${encodeURIComponent(c.steamid)}">${esc(c.name || c.steamid)}</a></div>
          <div class="steamname muted small"></div>
          <div class="fclevel small" hidden></div>
          <div class="links"><a href="${esc(c.links.steam)}" target="_blank" rel="noopener">Steam</a>
            <a class="faceit" target="_blank" rel="noopener" title="FACEIT needs a key (Setup, Connections)">FACEIT</a>
            <a href="${esc(c.links.leetify)}" target="_blank" rel="noopener">Leetify</a></div></div>
      </div>
      <div class="edit"><label>Status ${select("status", data.statuses, c.status, c.steamid)}</label>
        <label>Role ${select("role", data.roles, c.role, c.steamid)}</label></div>
      <div class="rtags small" data-roles="${esc(c.steamid)}"></div>
      ${stats}
      <div class="nsum">${notesLine(c.notes, c.name || c.steamid)}</div>
      <div class="nact"><button type="button" data-notes="show">Notes</button> <button type="button" data-notes="add">+ Note</button></div>
      <div class="nbox" hidden></div>
    </div>`;
  }

  function addCard(data) {
    return `<div class="pcard add" id="addcard"><button id="addbtn" title="Add a player by Steam id">+</button>
      <form id="addform" hidden><label>Steam ids or names, one per line<textarea name="players" rows="4" placeholder="76561198000000000, Name"></textarea></label>
      <label>Status ${select("newstatus", data.statuses, "active", "")}</label>
      <div><button type="submit">Add</button> <button type="button" id="addcancel">Cancel</button></div><p class="msg small"></p></form></div>`;
  }

  async function renderTeam() {
    const data = await get("/api/team/cards");
    const t = data.team;
    $("content").innerHTML = `<h1>${esc(t.name)} roster</h1>
      <p class="sub">${esc(t.region || "")}${t.current_division ? ` &middot; ${esc(t.current_division)}` : ""}${t.target_division ? `, aiming for ${esc(t.target_division)}` : ""}
        &middot; <a href="/setup?o=team">Team settings</a> &middot; <a href="/teams?o=roster">Roster history</a></p>
      <div class="pgrid" id="cards">${data.cards.map((c) => card(c, data)).join("")}${addCard(data)}</div>
      ${data.former.length ? `<details class="former"><summary>${data.former.length} former player${data.former.length > 1 ? "s" : ""}</summary>
        <div class="pgrid">${data.former.map((c) => card(c, data)).join("")}</div></details>` : ""}
      <p class="muted small">${data.notes.map(esc).join(" ")}</p>
      <h1 style="margin-top:22px">${esc(t.name)} profile</h1>
      <div id="perf"><p class="spin">Loading the matches...</p></div>
      <div id="more"></div>`;
    wireCards();
    const ids = [...data.cards, ...data.former].map((c) => c.steamid);
    profiles(ids);
    faceit(ids);
    roleTags("my team");
    perf("my team");  // My Team's other reports are its sub-tabs now (D-153)
  }

  // --- notes on the cards: closed until clicked, so a shared screen shows nothing personal by default --------
  const CATS = ["role", "comms", "hardware", "other", "vision", "mental"];
  const PERSONAL = ["vision", "mental"];
  let wired = false;

  function noteForm() {
    return `<form class="nform">
      <label>Category <select name="category">${CATS.map((k) => `<option value="${k}">${esc(words(k))}</option>`).join("")}</select></label>
      <textarea name="text" rows="3" placeholder="A coaching observation" required></textarea>
      <label class="chk"><input type="checkbox" name="private"> Private (stays on this computer, never shown to an AI)</label>
      <label class="chk"><input type="checkbox" name="keep"> Not private, but keep it from the AI</label>
      <div><button type="submit">Save note</button> <button type="button" data-notes="close">Cancel</button></div>
      <p class="msg small"></p></form>`;
  }

  async function showNotes(box, sid, all) {
    box.innerHTML = '<p class="spin small">Loading...</p>';
    box.hidden = false;
    const res = await tool("@notes_list", { player: sid, show_private: !!all });
    const rows = res.notes.filter((n) => all || !PERSONAL.includes(n.category)).slice().reverse();
    const kept = res.notes.length - rows.length;
    const notShown = res.not_shown && !/^0 /.test(res.not_shown) ? res.not_shown.replace(/ \(tick.*\)$/, "") : "";
    box.innerHTML = `<label class="chk small"><input type="checkbox" data-notes="all" ${all ? "checked" : ""}> Show private and personal (vision, mental) notes</label>
      ${rows.length ? `<ul class="nlist">${rows.map((n) => `<li data-id="${esc(n.id)}"><div>${esc(n.text)}</div>
        <div class="muted small">${esc(n.date || "")}, ${esc(words(n.category))}${n.private ? ", private" : !n.share_with_ai ? ", kept from AI" : ""}
        <button type="button" class="link" data-notes="del" title="Delete this note">delete</button></div></li>`).join("")}</ul>`
        : `<p class="muted small">No notes${all ? "" : " to show"}.</p>`}
      ${!all && (kept || notShown) ? `<p class="muted small">${kept ? `${kept} personal note${kept > 1 ? "s" : ""} not shown. ` : ""}${esc(notShown)}</p>` : ""}
      <div><button type="button" data-notes="close">Close</button></div>`;
  }

  const keepScroll = () => { const y = window.scrollY; renderTeam().then(() => window.scrollTo(0, y)).catch(fail); };

  function wireNotes(root) {
    root.addEventListener("click", async (e) => {
      const b = e.target.closest("[data-notes]");
      if (!b || b.tagName === "INPUT") return;
      const cardEl = b.closest(".pcard"), sid = cardEl.dataset.sid, box = cardEl.querySelector(".nbox");
      const act = b.dataset.notes;
      try {
        if (act === "close") { box.hidden = true; box.innerHTML = ""; }
        else if (act === "show") await showNotes(box, sid, false);
        else if (act === "add") {
          box.innerHTML = noteForm(); box.hidden = false;
          const f = box.querySelector("form");
          f.text.focus();
          f.onsubmit = async (ev) => {
            ev.preventDefault();
            const msg = f.querySelector(".msg");
            msg.textContent = "Saving...";
            try {
              await tool("@notes_add", { player: sid, category: f.category.value, text: f.text.value.trim(), private: f.private.checked, keep_from_ai: f.keep.checked });
              keepScroll();
            } catch (err) { msg.textContent = err.message; }
          };
        } else if (act === "del") {
          const li = b.closest("li");
          if (!confirm("Delete this note? This cannot be undone.")) return;
          await tool("@notes_delete", { note_id: li.dataset.id });
          keepScroll();
        }
      } catch (err) { box.hidden = false; box.innerHTML = `<p class="err small">${esc(err.message)}</p>`; }
    });
    root.addEventListener("change", (e) => {
      const c = e.target.closest('input[data-notes="all"]');
      if (!c) return;
      const cardEl = c.closest(".pcard");
      showNotes(cardEl.querySelector(".nbox"), cardEl.dataset.sid, c.checked).catch(fail);
    });
  }

  function wireCards() {
    if (!wired) { wireNotes($("content")); wired = true; }
    document.querySelectorAll("select[data-edit]").forEach((sel) => {
      if (sel.dataset.edit === "newstatus") return;
      const was = sel.value;
      sel.onchange = async () => {
        const cardEl = sel.closest(".pcard");
        const status = cardEl.querySelector('[data-edit="status"]').value, role = cardEl.querySelector('[data-edit="role"]').value;
        if (sel.dataset.edit === "status" && !confirm(`Record a roster change: ${status} from today? The old entry stays in the roster history.`)) { sel.value = was; return; }
        try {
          await tool("set_roster_entry", { player: sel.dataset.sid, status, ...(role ? { role } : {}) });
          $("status").textContent = "Saved.";
          if (sel.dataset.edit === "status") renderTeam().catch(fail);
        } catch (e) { sel.value = was; alert(e.message); }
      };
    });
    const form = $("addform");
    $("addbtn").onclick = () => { form.hidden = false; $("addbtn").hidden = true; form.players.focus(); };
    $("addcancel").onclick = () => { form.hidden = true; $("addbtn").hidden = false; };
    form.onsubmit = async (e) => {
      e.preventDefault();
      const msg = form.querySelector(".msg");
      msg.textContent = "Adding...";
      try {
        const res = await tool("@roster_add_many", { players: form.players.value, status: form.querySelector('[data-edit="newstatus"]').value });
        if (res.problems.length) { msg.innerHTML = res.problems.map((p) => `${esc(p.line)}: ${esc(p.problem)}`).join("<br>"); return; }
        renderTeam().catch(fail);
      } catch (err) { msg.textContent = err.message; }
    };
  }

  async function profiles(ids) {
    if (!ids.length) return;
    try {
      const res = await get(`/api/steam/profiles?ids=${ids.join(",")}`);
      for (const [sid, p] of Object.entries(res.profiles)) {
        document.querySelectorAll(`.pcard[data-sid="${sid}"]`).forEach((el) => {
          if (p.avatar) {
            const img = new Image();
            img.alt = ""; img.src = p.avatar;
            img.onload = () => { const a = el.querySelector(".ava"); a.innerHTML = ""; a.appendChild(img); };
          }
          if (p.steam_name) el.querySelector(".steamname").textContent = `Steam: ${p.steam_name}`;
        });
      }
      if (res.problem) $("status").textContent = `Steam: ${res.problem}`;
    } catch { /* avatars are a convenience */ }
  }

  async function faceit(ids) {
    try {
      const res = await get(`/api/faceit/links?ids=${ids.join(",")}`);
      for (const [sid, f] of Object.entries(res.links || {})) {
        document.querySelectorAll(`.pcard[data-sid="${sid}"] .faceit`).forEach((a) => {
          if (f && f.url) {
            a.href = f.url; a.title = `${f.nickname || ""}${f.level ? `, level ${f.level}` : ""}${f.elo ? `, ${f.elo} Elo` : ""}`; a.classList.add("on");
            const lv = a.closest(".pcard").querySelector(".fclevel");
            if (lv && (f.level || f.elo)) {
              const band = levelBand(f.level);
              lv.innerHTML = (f.level ? `<span class="lvl ${band}" title="FACEIT level">Level ${esc(f.level)}</span>` : "") + (f.elo ? ` <span>${esc(f.elo)} Elo</span>` : "") + (f.nickname ? ` <span class="muted">${esc(f.nickname)}</span>` : "");
              lv.hidden = false;
            }
          } else a.title = "no FACEIT account found for this Steam id";
        });
      }
    } catch { /* links are a convenience */ }
  }

  // --- performance chart and match history (My Team and The Ops) -------------------------------------------------
  async function perf(team) {
    const box = $("perf");
    let d;
    try { d = await get(`/api/team/performance?team=${encodeURIComponent(team)}`); }
    catch (e) { box.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
    const players = d.players.slice(0, SMChart.COLORS.length);
    const color = Object.fromEntries(players.map((p, k) => [p.steamid, SMChart.COLORS[k]]));
    const on = new Set(d.default_on.filter((s) => color[s]));
    const metricKeys = Object.keys(d.metrics);
    const state = { metric: metricKeys.includes(params.get("metric")) ? params.get("metric") : "kd", rolling: false };
    const extra = d.players.length - players.length;
    box.innerHTML = `<div class="card wide perfcard"><h2>Performance by match</h2>
      <div class="ctrl"><div class="chips">${players.map((p) => `<button class="chip" data-sid="${esc(p.steamid)}" aria-pressed="${on.has(p.steamid)}"><i style="background:${color[p.steamid]}"></i>${esc(p.name)}</button>`).join("")}</div>
        <label>Metric <select id="metric">${metricKeys.map((k) => `<option value="${k}"${k === state.metric ? " selected" : ""}>${esc(d.metrics[k])}</option>`).join("")}</select></label>
        <label class="check"><input type="checkbox" id="rolling"> ${d.rolling}-match average</label></div>
      <div id="chart"></div>
      <p class="muted small">${d.sample.matches} matches, ${d.sample.rounds} rounds. ${d.notes.map(esc).join("; ")}.${extra > 0 ? ` ${extra} more players with fewer rounds are not charted.` : ""} Matches run oldest (#1) to newest; click a point to open that match.</p>
      <details><summary>As a table</summary><div id="ptable"></div></details></div>
      <div class="card wide"><h2>Match history</h2>${history(d.history, d.my_team)}</div>`;
    const mi = Object.fromEntries(d.matches.map((m) => [m.i, m]));
    const fmt = (v) => (state.metric === "hs_kills" || state.metric === "kills" ? Math.round(v) : Math.round(v * 100) / 100);
    const draw = () => {
      const series = players.filter((p) => on.has(p.steamid)).map((p) => {
        let pts = p.points.map((q) => ({ i: q.i, v: q[state.metric], n: q.rounds }));
        if (state.rolling) {
          pts = pts.map((q, k) => {
            const win = pts.slice(Math.max(0, k - d.rolling + 1), k + 1).filter((x) => x.v != null);
            return { ...q, v: win.length ? win.reduce((a, x) => a + x.v, 0) / win.length : null };
          });
        }
        return { name: p.name, color: color[p.steamid], points: pts };
      });
      const days = Array.from({ length: d.matches.length }, (_, i) => (mi[i] && mi[i].played_at ? mi[i].played_at.slice(5, 10) : ""));
      const useDates = days.every(Boolean) && new Set(days).size > days.length / 2;
      SMChart.line($("chart"), {
        series, xCount: d.matches.length, fmt, title: d.metrics[state.metric],
        // real dates once FACEIT gave them (D-121); match numbers while the stored dates are mostly the same day
        xLabel: (i) => (useDates ? days[i] : `#${i + 1}`),
        tipTitle: (i) => (mi[i] ? `#${i + 1} · ${mi[i].played_at || ""} · ${mapName(mi[i].map)} · ${mi[i].mode || ""}` : ""),
        onClick: (i) => { if (mi[i]) location.href = `/replay?match=${encodeURIComponent(mi[i].match_id)}`; },
      });
      $("ptable").innerHTML = `<table class="t"><tr><th>Match</th>${series.map((s) => `<th>${esc(s.name)}</th>`).join("")}</tr>` +
        d.matches.map((m) => `<tr><td>${esc(m.played_at || "")} ${esc(mapName(m.map))}</td>${series.map((s) => {
          const q = s.points.find((x) => x.i === m.i);
          return `<td class="num">${q && q.v != null ? esc(fmt(q.v)) : "-"}</td>`;
        }).join("")}</tr>`).join("") + "</table>";
    };
    box.querySelectorAll(".chip").forEach((b) => (b.onclick = () => {
      const s = b.dataset.sid;
      if (on.has(s)) on.delete(s); else on.add(s);
      b.setAttribute("aria-pressed", on.has(s));
      draw();
    }));
    $("metric").onchange = (e) => { state.metric = e.target.value; draw(); };
    $("rolling").onchange = (e) => { state.rolling = e.target.checked; draw(); };
    draw();
    let w = box.clientWidth;
    window.addEventListener("resize", () => { if (Math.abs(box.clientWidth - w) > 40) { w = box.clientWidth; draw(); } });
  }

  function history(rows, mine) {
    if (!rows.length) return '<p class="muted">No matches stored.</p>';
    return `<table class="t hist"><tr><th>Date</th><th>Mode</th><th>${mine ? "Opponent" : "Against"}</th><th>Result</th><th>Score</th><th>Map</th><th></th></tr>` +
      rows.map((h) => `<tr class="go" data-href="/demos?o=match&match=${encodeURIComponent(h.match_id)}" title="Open the match report"><td>${esc(h.played_at || "-")}</td><td>${words(h.mode)}</td>` +
        `<td>${OPS || !mine ? esc(h.opponent) : `<a href="/ops?team=${encodeURIComponent(h.opponent)}">${esc(h.opponent)}</a>`}</td>` +
        `<td><span class="pill ${h.result === "win" ? "W" : "L"}">${h.result === "win" ? "WIN" : h.result === "loss" ? "LOSS" : "DRAW"}</span></td>` +
        `<td class="num">${esc(h.score.replace("-", " / "))}</td>` +
        `<td class="mapc"><span>${esc(mapName(h.map))}</span><img class="thumb" alt="" loading="lazy" src="/api/radar/${encodeURIComponent(h.map)}"></td>` +
        `<td class="acts"><a href="/demos?o=match&match=${encodeURIComponent(h.match_id)}" title="Match report">report</a> <a href="${esc(h.links.heatmap)}" title="Heatmap">heatmap</a>${h.links.flagged ? ` <a href="${esc(h.links.flagged)}" title="Flagged moments">moments</a>` : ""} <a href="${esc(h.links.replay)}" title="Replay">›</a></td></tr>`).join("") +
      "</table>";
  }

  document.addEventListener("click", (e) => {
    const tr = e.target.closest("tr.go");
    if (tr && !e.target.closest("a")) location.href = tr.dataset.href;
  });
  document.addEventListener("error", (e) => { if (e.target.classList && e.target.classList.contains("thumb")) e.target.remove(); }, true);

  // --- links to the reports of this sub-menu ------------------------------------------------------------------------
  function moreLinks(group, team) {
    const show = (sections) => {
      // My Team: its own sub-tabs; The Ops: the Opponents tab's reports and the team profile (D-153)
      const ids = group === "The Ops" ? [["opponents", null], ["teams", "profile"]] : [["teams", null]];
      const opts = ids.flatMap(([sid, only]) => {
        const s = sections.find((x) => x.id === sid);
        return s ? s.options.filter((o) => !o.page && !o.hidden && (!only || o.id === only)).map((o) => [s.id, o]) : [];
      });
      const ic = (n) => (window.SMIcon ? window.SMIcon(n) : "");
      $("more").innerHTML = `<div class="card wide"><h2>More about ${esc(team || "your team")}</h2><div class="optlist">${opts.map(([sid, o]) =>
        `<a href="/${sid}?o=${o.id}${team ? `&team=${encodeURIComponent(team)}` : ""}">${ic(o.icon)}${esc(o.label)}</a>`).join("")}</div></div>`;
    };
    if (window.STRATMAX_MENU) show(window.STRATMAX_MENU);
    else document.addEventListener("stratmax-menu", (e) => show(e.detail), { once: true });
  }

  // --- The Ops ---------------------------------------------------------------------------------------------------------
  async function renderOps() {
    const data = await get("/api/ops");
    const sel = params.get("team");
    const cards = data.teams.map((t) => `<a class="ocard${t.team === sel ? " on" : ""}" href="/ops?team=${encodeURIComponent(t.team)}">
        <div class="name">${esc(t.team)}${t.scouting_enabled ? ' <span class="badge" title="Full scouting views allowed: a benchmark preset scouts this team (its benchmark demos count here)">scouting</span>' : ""}</div>
        <div>${t.met ? `<span class="${t.won > t.lost ? "won" : t.won < t.lost ? "lost" : ""}">${t.won}-${t.lost}</span> <span class="muted">against you</span>` : '<span class="muted">not met yet</span>'}${t.opponent_demos + (t.benchmark_demos || 0) ? ` <span class="badge" title="Demos tagged opponent, and benchmark demos of a scouted team">${t.opponent_demos + (t.benchmark_demos || 0)} scouting demo${t.opponent_demos + (t.benchmark_demos || 0) > 1 ? "s" : ""}</span>` : ""}</div>
        <div class="muted small">${t.last_met ? `last met ${esc(t.last_met.slice(0, 10))} · ` : ""}${t.maps.map((m) => esc(mapName(m))).join(", ")}</div></a>`).join("");
    $("content").innerHTML = `<h1>The Ops</h1><p class="sub">The teams you met, teams in demos you tagged as opponent, and the teams a benchmark preset scouts (for example every team of your division). Pick one for its performance and matches. Tag other scouting demos under Demos (Tag matches: opponent).</p>
      ${data.teams.length ? `<div class="ogrid">${cards}</div>` : '<p class="muted">No opponents stored yet.</p>'}
      <p class="muted small">${data.notes.map(esc).join(" ")}</p>
      ${sel ? `<h1 style="margin-top:22px">${esc(sel)}</h1>
        <div class="tabs2" role="tablist" aria-label="${esc(sel)}"><button type="button" role="tab" data-tab="profile"${TAB === "prep" ? "" : ' class="on"'}>Profile</button><button type="button" role="tab" data-tab="prep"${TAB === "prep" ? ' class="on"' : ""} title="Both map pools side by side and a Bo1/Bo3 veto walkthrough">Prep</button><button type="button" role="tab" data-tab="plays"${TAB === "plays" ? ' class="on"' : ""} title="Their rounds grouped into recurring plays per map and side">Their plays</button></div>
        <div id="tab-profile"${TAB !== "profile" ? " hidden" : ""}><div id="fscout"><div class="spin box"><span>Getting ${esc(sel)}${/s$/i.test(sel) ? "'" : "'s"} roster, results and maps from FACEIT... <span class="muted">The first look at a team can take 10 to 20 seconds; after that it is quick.</span></span></div></div><div id="oroles"></div><div id="perf"><p class="spin">Loading...</p></div><div id="more"></div></div>
        <div id="tab-prep"${TAB === "prep" ? "" : " hidden"}><div id="prep"></div></div>
        <div id="tab-plays"${TAB === "plays" ? "" : " hidden"}><div id="tplays"></div></div>` : ""}`;
    if (!sel) return;
    let profiled = false, prepped = false, played = false;
    const show = (tab) => {
      TAB = tab;
      document.querySelectorAll("[data-tab]").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
      $("tab-profile").hidden = tab !== "profile";
      $("tab-prep").hidden = tab !== "prep";
      $("tab-plays").hidden = tab !== "plays";
      const u = new URL(location.href);
      if (tab !== "profile") u.searchParams.set("tab", tab); else u.searchParams.delete("tab");
      window.history.replaceState(null, "", u);
      if (tab === "profile" && !profiled) {
        profiled = true; scout(sel, params.get("fid")); perf(sel); moreLinks("The Ops", sel);
        const t = data.teams.find((x) => x.team === sel);
        if (t && t.scouting_enabled) roleTags(sel, true);
        else $("oroles").innerHTML = '<p class="muted small">Roles: shown only for teams with scouting on (a benchmark preset scouts them), since roles are part of a habits profile.</p>';
      }
      if (tab === "prep" && !prepped) { prepped = true; prep(sel, params.get("fid")); }
      if (tab === "plays" && !played) { played = true; theirPlays(sel, (data.teams.find((x) => x.team === sel) || {}).maps || []); }
    };
    document.querySelectorAll("[data-tab]").forEach((b) => { b.onclick = () => show(b.dataset.tab); });
    show(TAB);
  }

  // --- The Ops > Their plays: rounds grouped into recurring plays (Phase 15, D-145) ---------------------------------
  const TP = { map: params.get("map") || "", side: params.get("side") === "CT" ? "CT" : "T", buy: params.get("buy") === "all" ? "all" : "full" };
  const NADE_COLOUR = { smoke: "#d7dde6", fire: "#ff8a3d" };
  const SLOT_COLOUR = ["#4fc3f7", "#ffd54f", "#81c784", "#f06292", "#b39ddb"];

  function miniMap(map, mini) {
    if (!mini) return "";
    const dots = mini.players.map((pts, i) => {
      const c = SLOT_COLOUR[i % SLOT_COLOUR.length];
      const live = pts.filter(Boolean);
      const line = live.length > 1 ? `<polyline points="${live.map((p) => p.join(",")).join(" ")}" fill="none" stroke="${c}" stroke-width="5" stroke-opacity=".7"/>` : "";
      return line + pts.map((p, j) => (p ? `<circle cx="${p[0]}" cy="${p[1]}" r="${j === pts.length - 1 ? 14 : 9}" fill="${c}" stroke="#000" stroke-width="3"/>` : "")).join("");
    }).join("");
    const nades = mini.nades.map((n) => `<circle cx="${n.at[0]}" cy="${n.at[1]}" r="${n.type === "smoke" ? 30 : 22}" fill="${NADE_COLOUR[n.type]}" fill-opacity=".45" stroke="${NADE_COLOUR[n.type]}" stroke-width="3"/>`).join("");
    return `<svg class="tpmini" viewBox="0 0 1024 1024" role="img" aria-label="Where the players of the typical round stand"><image href="/api/radar/${encodeURIComponent(map)}" width="1024" height="1024"/>${nades}${dots}</svg>`;
  }

  async function theirPlays(team, maps) {
    const box = $("tplays");
    if (!TP.map || !maps.includes(TP.map)) TP.map = maps[0] || "";
    if (!TP.map) { box.innerHTML = '<p class="muted">No stored maps for this team.</p>'; return; }
    const btn = (k, v, label) => `<button type="button" data-tp${k}="${v}"${TP[k] === v ? ' class="on"' : ""}>${label}</button>`;
    const ctl = `<div class="pctl"><span class="tabs2">${maps.map((m) => btn("map", m, esc(mapName(m)))).join("")}</span>
      <span class="tabs2">${btn("side", "T", "T side")}${btn("side", "CT", "CT side")}</span>
      <span class="tabs2" title="Pistols and eco rounds look different from bought rounds">${btn("buy", "full", "Full buys")}${btn("buy", "all", "All rounds")}</span></div>`;
    box.innerHTML = `${ctl}<div class="spin box"><span>Grouping ${esc(team)}${/s$/i.test(team) ? "'" : "'s"} ${TP.side} rounds on ${esc(mapName(TP.map))}...</span></div>`;
    const wire = () => box.querySelectorAll("[data-tpmap],[data-tpside],[data-tpbuy]").forEach((b) => {
      b.onclick = () => {
        for (const k of ["map", "side", "buy"]) if (b.dataset["tp" + k]) TP[k] = b.dataset["tp" + k];
        const u = new URL(location.href);
        u.searchParams.set("map", TP.map); u.searchParams.set("side", TP.side); u.searchParams.set("buy", TP.buy);
        window.history.replaceState(null, "", u);
        theirPlays(team, maps);
      };
    });
    wire();
    let d;
    try { d = await get(`/api/team/plays?${new URLSearchParams({ team, map: TP.map, side: TP.side, buy: TP.buy })}`); }
    catch (e) { box.innerHTML = ctl + `<p class="err">${esc(e.message)}</p>`; wire(); return; }
    if (!d.allowed) { box.innerHTML = `<p class="muted">${esc(d.why)}</p>`; return; }
    const s = d.sample;
    const cards = d.plays.map((p) => {
      const stand = p.stand.map((x) => `<li><strong>${x.t} s</strong> (${x.alive} alive): ${x.zones.map((z) => `${esc(z.zone)}${z.players > 1 ? ` x${z.players}` : ""}`).join(", ") || "-"}</li>`).join("");
      const util = Object.entries(p.utility).filter(([, n]) => n).map(([k, n]) => `${n} ${k}${n > 1 ? "s" : ""}`).join(", ") || "no smokes or fires";
      const sites = p.sites ? Object.entries(p.sites).sort((a, b) => b[1] - a[1]).map(([k, n]) => `${k === "none" ? "no plant" : `${esc(k)} site`} ${n}`).join(", ") : "";
      const ex = p.examples.map((e) => `<li><a href="${esc(e.replay)}">${esc(e.played_at || "")} vs ${esc(e.opponent || "?")}, round ${e.cs2_round ?? e.round}</a> <span class="${e.won ? "won" : "lost"}">${e.won ? "won" : "lost"}</span>${e.typical ? ' <span class="badge">typical</span>' : ` <span class="muted small">distance ${e.distance}</span>`}</li>`).join("");
      return `<div class="card tpcard"><div class="tpgrid"><div>${miniMap(d.map, p.mini)}</div><div>
        <h3>Play ${p.id}: ${p.rounds} rounds <span class="muted small">(${Math.round(p.share * 100)} % of the rounds)</span></h3>
        <p>Won ${p.won} of ${p.rounds} (${p.win_pct} %) ${conf(p.confidence)} <span class="muted small" title="Average distance between the rounds of this group (0 = the same round)">spread ${p.spread}</span></p>
        <ul class="small tpstand">${stand}</ul>
        <p class="small">Utility by ${d.settings.times[d.settings.times.length - 1] + 5} s (typical): ${util}${p.first_utility_s != null ? `, first at ${p.first_utility_s} s` : ""}.${sites ? ` Bomb: ${sites}${p.plant_s != null ? `, planted at ${p.plant_s} s (median)` : ""}.` : ""}</p>
        <details><summary>Example rounds (${p.examples.length} of ${p.rounds})</summary><ul class="small">${ex}</ul></details>
        <div class="tpsave"><input type="text" maxlength="80" placeholder="Name this play" aria-label="Name for play ${p.id}" data-tpname="${p.id}"> <button type="button" data-tpsave="${p.id}" title="Save it to the strat board, made from the typical round with the others as examples">Save as play</button> <span class="small" data-tpmsg="${p.id}"></span></div>
      </div></div></div>`;
    }).join("");
    box.innerHTML = `${ctl}<p class="sub">${s.rounds} ${TP.buy === "full" ? "full-buy " : ""}${TP.side} rounds of ${esc(d.team)} on ${esc(mapName(d.map))} in ${s.matches} match${s.matches === 1 ? "" : "es"} ${conf(s.confidence)}: ${d.plays.length} recurring play${d.plays.length === 1 ? "" : "s"}, ${d.other_rounds} round${d.other_rounds === 1 ? "" : "s"} like no other.</p>
      ${cards || '<p class="muted">No group of similar rounds big enough yet. More demos of this team, or All rounds, can help.</p>'}
      ${(d.other_by_site || []).length ? `<div class="card tpcard"><h3>Other variations <span class="muted small">(rounds like no other${d.side === "T" ? ", by bomb site" : ""})</span></h3><ul class="small">${d.other_by_site.map((o) => `<li><strong>${o.site === "all" ? "All" : o.site === "none" ? "No plant" : `${esc(o.site)} site`}</strong>: ${o.rounds} round${o.rounds === 1 ? "" : "s"}, won ${o.won} (${o.win_pct} %) ${conf(o.confidence)} ${o.examples.map((e) => `<a href="${esc(e.replay)}">r${e.cs2_round ?? e.round}</a>`).join(" ")}</li>`).join("")}</ul></div>` : ""}
      <p class="muted small">${d.notes.map(esc).join(" ")}</p>`;
    wire();
    box.querySelectorAll("[data-tpsave]").forEach((b) => {
      b.onclick = async () => {
        const id = b.dataset.tpsave, name = box.querySelector(`[data-tpname="${id}"]`).value.trim(), msg = box.querySelector(`[data-tpmsg="${id}"]`);
        if (!name) { msg.textContent = "Give it a name first."; return; }
        b.disabled = true; msg.textContent = "Saving...";
        try {
          const r = await fetch("/api/team/plays/save", { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": token },
            body: JSON.stringify({ team, map: TP.map, side: TP.side, buy: TP.buy, group: Number(id), name }) });
          const j = await r.json();
          if (!r.ok) throw new Error(j.error || r.statusText);
          msg.innerHTML = `Saved with ${j.examples} example rounds. <a href="/playbook?map=${encodeURIComponent(j.play.map)}&play=${encodeURIComponent(j.play.id)}">Open on the strat board</a>`;
        } catch (e) { msg.textContent = e.message; b.disabled = false; }
      };
    });
  }

  // --- The Ops > Prep: both map pools side by side and the veto walkthrough (Phase 14, D-143) ---------------------
  const PREP = { format: params.get("format") === "bo1" ? "bo1" : "bo3", first: params.get("first") === "them" ? "them" : "us", steps: [] };
  const pctOf = (won, n) => (n ? `${Math.round((100 * won) / n)} %` : "-");
  const sideCell = (x, k) => { const s = (x || {})[k] || {}; return s.rounds ? `${pctOf(s.won, s.rounds)} <span class="muted small">${s.rounds}</span>` : '<span class="muted">-</span>'; };
  const wl = (w, n) => (n ? `${w}-${n - w}` : '<span class="muted">-</span>');

  async function prep(team, fid) {
    const box = $("prep");
    box.innerHTML = `<div class="spin box"><span>Putting the map pools side by side... <span class="muted">With FACEIT, the first look at a team can take 10 to 20 seconds.</span></span></div>`;
    const q = new URLSearchParams({ team, format: PREP.format, first: PREP.first });
    if (fid) q.set("fid", fid);
    if (PREP.steps.some(Boolean)) q.set("steps", PREP.steps.map((x) => x || "").join(","));
    let d;
    try { d = await get(`/api/prep?${q}`); } catch (e) { box.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
    const us = d.us, them = d.opponent;
    const fmtBtn = (v, label) => `<button type="button" data-pf="${v}"${PREP.format === v ? ' class="on"' : ""}>${label}</button>`;
    const firstBtn = (v, label) => `<button type="button" data-pfirst="${v}"${PREP.first === v ? ' class="on"' : ""}>${label}</button>`;
    const steps = d.veto.steps.map((s, i) => {
      const who = s.actor === "us" ? esc(us) : esc(them);
      const how = s.set_by_user ? '<span class="badge">set</span>' : s.assumed ? '<span class="badge warn" title="FACEIT gives no ban order: this is only a hint from their map records. Set what they really did.">assumed</span>' : '<span class="badge">suggested</span>';
      const opts = s.options.map((m) => `<option value="${esc(m)}"${m === s.map ? " selected" : ""}>${esc(mapName(m))}${m === s.suggestion.map ? (s.actor === "us" ? " (suggested)" : " (hint)") : ""}</option>`).join("");
      return `<tr class="${s.actor}"><td class="num">${s.step}</td><td>${who}</td><td>${esc(s.action)}</td>
        <td><select data-step="${i}" aria-label="Step ${s.step} map">${opts}</select> ${how}</td>
        <td class="small">${s.set_by_user && s.map !== s.suggestion.map ? `Set by you. <span class="muted">${s.actor === "us" ? "Suggested" : "Hint"}: ${esc(mapName(s.suggestion.map))}, ${esc(s.suggestion.reason)}</span>` : `${s.actor === "us" ? "" : '<span class="muted">Hint from their map records only: </span>'}${esc(s.suggestion.reason)}`}</td></tr>`;
    }).join("");
    const left = d.veto.left ? `<tr class="left"><td></td><td></td><td>${d.format === "bo3" ? "decider" : "played"}</td><td><strong>${esc(mapName(d.veto.left))}</strong></td><td class="small muted">the map left</td></tr>` : "";
    const played = d.veto.played.map((m) => `<strong>${esc(mapName(m))}</strong>`).join(", ");
    const rows = d.maps.map((r) => {
      const u = r.us, t = r.them_demo, f = r.them_faceit, rc = r.them_recent, e = r.edge;
      const cls = d.veto.played.includes(r.map) ? "pl" : "";
      return `<tr class="${cls}"><td>${esc(mapName(r.map))}</td><td class="num">${r.pool_rank || "-"}</td>
        <td class="num">${wl(u.matches_won || 0, u.matches || 0)}</td><td class="num" title="${esc(u.lineup || "")}">${pctOf(u.won, u.rounds)} <span class="muted small">${u.rounds}</span></td><td class="num">${sideCell(u, "CT")}</td><td class="num">${sideCell(u, "T")}</td><td>${conf(u.confidence)}</td>
        <td class="num">${wl(t.matches_won || 0, t.matches || 0)}</td><td class="num">${pctOf(t.won, t.rounds)} <span class="muted small">${t.rounds}</span></td><td class="num">${sideCell(t, "CT")}</td><td class="num">${sideCell(t, "T")}</td><td>${conf(t.confidence)}</td>
        <td class="num fc">${f ? wl(f.won, f.played) : '<span class="muted">-</span>'}</td><td class="num fc">${rc ? wl(rc.won, rc.played) : '<span class="muted">-</span>'}</td>
        <td class="num" title="${esc(e.reasons.join("; "))}"><strong>${e.score > 0 ? "+" : ""}${e.score}</strong></td></tr>`;
    }).join("");
    const sides = d.maps.filter((r) => d.veto.played.includes(r.map) && r.side_choice).map((r) => {
      const sc = r.side_choice, ct = sc.by_side.CT, t = sc.by_side.T;
      return `<li><strong>${esc(mapName(r.map))}</strong>: start <strong>${sc.start}</strong>${sc.close ? " (close)" : ""} if we choose. Our CT against their T ${ct.edge > 0 ? "+" : ""}${ct.edge} (n=${ct.n_ours}/${ct.n_theirs}), our T against their CT ${t.edge > 0 ? "+" : ""}${t.edge} (n=${t.n_ours}/${t.n_theirs}).</li>`;
    }).join("");
    const sm = d.sample;
    box.innerHTML = `<div class="card wide prep">
      <h2>Veto walkthrough</h2>
      <div class="pctl"><span class="tabs2">${fmtBtn("bo1", "Bo1")}${fmtBtn("bo3", "Bo3")}</span>
        <span class="tabs2"><span class="muted small" style="align-self:center">Bans first:</span>${firstBtn("us", esc(us))}${firstBtn("them", esc(them))}</span>
        <button type="button" id="preset" title="Back to the suggestions">Reset</button>
        <button type="button" id="prpdf" title="The prep as a PDF in the StratMax folder (exports\\ai)">Save as PDF</button></div>
      <table class="t veto"><tr><th class="num">Step</th><th>Team</th><th>Action</th><th>Map</th><th>Why</th></tr>${steps}${left}</table>
      <p>Maps to prepare: ${played || "-"}${d.veto.assumed_steps.length ? ` <span class="muted small">(steps ${d.veto.assumed_steps.join(", ")} are assumed: set what ${esc(them)} really did and the rest follows)</span>` : ""}</p>
      ${sides ? `<ul class="small">${sides}</ul>` : ""}
      ${d.veto.notes.length ? `<p class="muted small">${d.veto.notes.map(esc).join(". ")}</p>` : ""}
      <p id="prmsg" class="small"></p></div>
      <div class="card wide prep fit"><h2>Map pools side by side</h2>
      <p class="muted small">Pool: ${esc(d.pool.source)}. Rows in your map pool order (team settings).</p>
      <table class="t pools"><tr><th rowspan="2">Map</th><th rowspan="2" class="num" title="Your map pool order (team settings)">Pool</th>
        <th colspan="5" class="grp">${esc(us)} (stored demos)</th><th colspan="5" class="grp">${esc(them)} (stored demos)</th>
        <th colspan="2" class="grp fc">${esc(them)} <span class="badge src">${esc(d.faceit.source)}</span></th><th rowspan="2" class="num" title="Our round share above 50 % minus theirs, thin samples pulled towards 50 %, small pool bonus, penalty for maps we've hardly played. Hover a value for its reasons.">Edge</th></tr>
        <tr><th class="num" title="Maps won and lost, every lineup">Maps</th><th class="num" title="Today's lineup when it has enough rounds on the map, else every lineup (hover a value)">Rounds won</th><th class="num">CT</th><th class="num">T</th><th>Conf.</th><th class="num">Maps</th><th class="num">Rounds won</th><th class="num">CT</th><th class="num">T</th><th>Conf.</th><th class="num" title="FACEIT's lifetime map record of this team">Lifetime</th><th class="num" title="Maps of their recent league matches">Recent</th></tr>
        ${rows}</table>
      <p class="muted small">${sm.us ? `${esc(us)}: ${sm.us.matches} matches, ${sm.us.rounds} rounds ${conf(sm.us.confidence)}. ` : ""}${sm.them ? `${esc(them)}: ${sm.them.matches} matches, ${sm.them.rounds} rounds ${conf(sm.them.confidence)}. ` : ""}${d.faceit.found ? "" : `FACEIT: ${esc(d.faceit.why || "not found")}. `}</p>
      <p class="muted small">${d.notes.map(esc).join(". ")}.</p></div>`;
    box.querySelectorAll("[data-pf]").forEach((b) => { b.onclick = () => { PREP.format = b.dataset.pf; PREP.steps = []; prep(team, fid); }; });
    box.querySelectorAll("[data-pfirst]").forEach((b) => { b.onclick = () => { PREP.first = b.dataset.pfirst; PREP.steps = []; prep(team, fid); }; });
    $("preset").onclick = () => { PREP.steps = []; prep(team, fid); };
    box.querySelectorAll("select[data-step]").forEach((sel) => {
      sel.onchange = () => {
        const i = Number(sel.dataset.step);
        PREP.steps = d.veto.steps.slice(0, i).map((s) => (s.set_by_user ? s.map : null));
        PREP.steps[i] = sel.value;
        prep(team, fid);
      };
    });
    $("prpdf").onclick = async () => {
      const msg = $("prmsg");
      msg.textContent = "Making the PDF...";
      try {
        const r = await fetch("/api/prep/pdf", { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": token },
          body: JSON.stringify({ team, fid, format: PREP.format, first: PREP.first, steps: PREP.steps.map((x) => x || "").join(",") }) });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || r.statusText);
        msg.innerHTML = `Saved: <a href="/api/ai/file/${encodeURIComponent(j.file)}" target="_blank" rel="noopener">${esc(j.file)}</a> <button type="button" class="link" id="prshow">Show in folder</button>${j.kind === "html" ? ` <span class="muted">${esc(j.notes[0])}</span>` : ""}`;
        $("prshow").onclick = () => fetch("/api/prep/reveal", { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": token }, body: JSON.stringify({ name: j.file }) });
      } catch (e) { msg.textContent = e.message; }
    };
  }

  // FACEIT's level colours: 1 grey, 2-3 green, 4-7 yellow, 8-9 orange, 10 red
  function levelBand(l) { return !l ? "" : l >= 10 ? "l10" : l >= 8 ? "l8" : l >= 4 ? "l4" : l >= 2 ? "l2" : "l1"; }

  // --- The Ops: FACEIT's scoreboard view of one opponent (D-122) -------------------------------------------------------
  async function scout(team, fid, refresh) {
    const box = $("fscout");
    let d;
    try { d = await get(`/api/faceit/team?name=${encodeURIComponent(team)}${fid ? `&fid=${encodeURIComponent(fid)}` : ""}${refresh ? "&refresh=1" : ""}`); }
    catch (e) { box.innerHTML = `<p class="muted small">FACEIT: ${esc(e.message)}</p>`; return; }
    if (!d.found) { box.innerHTML = `<p class="muted small">FACEIT: ${esc(d.why)}</p>`; return; }
    const pct = (w, n) => (n ? Math.round((100 * w) / n) : 0);
    const roster = d.roster.map((p) => `<tr data-rsid="${esc(p.steamid || "")}"><td>${p.faceit_url ? `<a href="${esc(p.faceit_url)}" target="_blank" rel="noopener">${esc(p.nickname)}</a>` : esc(p.nickname)}</td>
      <td>${p.level ? `<span class="lvl ${levelBand(p.level)}">Level ${esc(p.level)}</span>` : ""}</td><td class="num">${p.elo ? esc(p.elo) : "-"}</td>
      <td class="num">${p.recent_matches}</td><td class="rcell small"></td></tr>`).join("");
    const mapRows = (rows, label) => rows.length ? `<table class="t"><tr><th>Map</th><th class="num">${label}</th><th class="num">Won</th><th>Win %</th></tr>` +
      rows.map((m) => `<tr><td>${esc(mapName(m.map))}</td><td class="num">${m.played}</td><td class="num">${m.won}</td>
        <td><span class="bar" style="width:${pct(m.won, m.played)}px"></span> ${pct(m.won, m.played)} %</td></tr>`).join("") + "</table>" : '<p class="muted small">None.</p>';
    const recent = d.recent.length ? `<table class="t"><tr><th>Date</th><th>Against</th><th>Result</th><th class="num">Score</th><th>Maps</th><th>League</th><th></th></tr>` +
      d.recent.map((r) => `<tr><td>${esc((r.date || "").slice(0, 10))}</td><td>${esc(r.opponent || "-")}</td>
        <td><span class="pill ${r.result === "win" ? "W" : "L"}">${r.result === "win" ? "WIN" : "LOSS"}</span></td><td class="num">${esc(r.score.replace("-", " / "))}</td>
        <td class="mp">${r.maps.map((m) => `<span class="${m.won ? "W" : "L"}">${esc(mapName(m.map))}</span>`).join(", ") || '<span class="muted">-</span>'}</td>
        <td class="small muted">${esc(r.competition || "")}</td>
        <td class="acts">${r.stored_match ? `<a href="/replay?match=${encodeURIComponent(r.stored_match)}">replay</a> ` : r.faceit_url ? '<span class="muted small" title="No demo of this match is stored: download it in the match room">no demo</span> ' : ""}${r.faceit_url ? `<a href="${esc(r.faceit_url)}" target="_blank" rel="noopener" title="Match room: the demo can be downloaded there">FACEIT</a>` : ""}</td></tr>`).join("") + "</table>"
      : '<p class="muted small">No recent FACEIT league matches found for this team.</p>';
    box.innerHTML = `<div class="card wide fscout"><h2>${esc(d.team.name)} on FACEIT <span class="badge src" title="Not from demos: results, maps and levels as FACEIT shows them">${esc(d.source)}</span></h2>
      <p class="sub">${d.record.matches ? `${d.record.won}-${d.record.lost} in their last ${d.record.matches} league matches` : ""}${d.team.faceit_url ? ` &middot; <a href="${esc(d.team.faceit_url)}" target="_blank" rel="noopener">team page</a>` : ""}</p>
      <div class="cols"><div><h3>Roster</h3><table class="t"><tr><th>Player</th><th>Level</th><th class="num">Elo</th><th class="num" title="Of their last 5 league matches">Last 5</th><th title="Provisional roles from the stored demos (not from FACEIT)">Roles (demos)</th></tr>${roster}</table></div>
        <div><h3>Maps they ended up on (recent)</h3>${mapRows(d.maps_recent, "Played")}<h3>All-time maps on FACEIT</h3>${mapRows(d.maps_lifetime.slice(0, 8), "Played")}</div></div>
      <h3>Recent league matches</h3>${recent}
      <p class="muted small">${d.notes.map(esc).join(". ")}. <button class="link" id="fsrefresh">Refresh from FACEIT</button></p></div>`;
    fillRoster();
    $("fsrefresh").onclick = () => {
      box.innerHTML = '<div class="spin box"><span>Asking FACEIT again...</span></div>';
      scout(team, fid, true);
    };
  }

  // --- provisional roles from the demos (Phase 14, D-143) -----------------------------------------------------------
  let ROLES = null;
  const tagHtml = (p) => (p.tags.length ? p.tags.map((t) => {
    const why = t.sides.map((s) => {
      const r = ((p.sides[s] || {}).roles || []).find((x) => x.role === t.role);
      return r ? `${s}: ${r.because} (n=${r.n})` : "";
    }).filter(Boolean).join("; ");
    return `<span class="rtag" title="${esc(why)}">${esc(t.role)} <span class="muted">${esc(t.sides.join("/"))}</span></span>`;
  }).join(" ") : '<span class="muted">no clear role</span>');
  function fillRoster() {
    if (!ROLES) return;
    const by = Object.fromEntries(ROLES.players.map((p) => [p.steamid, p]));
    document.querySelectorAll("tr[data-rsid]").forEach((tr) => {
      const p = by[tr.dataset.rsid];
      const cell = tr.querySelector(".rcell");
      if (cell) cell.innerHTML = p ? tagHtml(p) : '<span class="muted">-</span>';
    });
  }
  async function roleTags(team, ops) {
    let d;
    try { d = await get(`/api/team/roles?team=${encodeURIComponent(team)}`); } catch (e) { return; }
    if (!d.allowed) { if (ops) $("oroles").innerHTML = `<p class="muted small">Roles: ${esc(d.why)}.</p>`; return; }
    ROLES = d;
    const by = Object.fromEntries(d.players.map((p) => [p.steamid, p]));
    document.querySelectorAll("[data-roles]").forEach((el) => {
      const p = by[el.dataset.roles];
      el.innerHTML = p ? `<span class="muted" title="Provisional roles from your stored demos: thresholds in config/analysis.yaml (fit). Hover a tag for its evidence.">Seen as</span> ${tagHtml(p)} <span class="muted">${p.rounds} rounds</span>` : "";
    });
    if (!ops) return;
    fillRoster();
    $("oroles").innerHTML = `<div class="card wide"><h2>Roles from their demos <span class="badge" title="Provisional labels from thresholds, each with its evidence and n">provisional</span></h2>
      <table class="t"><tr><th>Player</th><th class="num">Rounds</th><th>T side</th><th>CT side</th></tr>
      ${d.players.map((p) => {
        const side = (s) => { const x = p.sides[s]; if (!x) return '<span class="muted">-</span>';
          return `${x.roles.length ? x.roles.map((r) => `<span class="rtag" title="${esc(r.because)} (n=${r.n})">${esc(r.role)}</span>`).join(" ") : '<span class="muted">none</span>'} <span class="muted small">${x.rounds}</span> ${conf(x.confidence)}`; };
        return `<tr><td>${esc(p.name || p.steamid)}</td><td class="num">${p.rounds}</td><td>${side("T")}</td><td>${side("CT")}</td></tr>`;
      }).join("")}</table>
      <p class="muted small">${d.sample.matches} matches, ${d.sample.rounds} rounds. ${d.notes.map(esc).join(". ")}.</p></div>`;
  }

  const fail = (e) => { $("content").innerHTML = `<p class="err">${esc(e.message)}</p>`; };
  (OPS ? renderOps() : renderTeam()).catch(fail);
})();
