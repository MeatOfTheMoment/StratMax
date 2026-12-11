// The StratMax Overview (Phase 12b, D-111; "what's new" in Phase 13, D-120): the newest match, the inbox and the
// form trend first, then your team at a glance, alerts and the latest official match.
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const mapName = (m) => esc(String(m || "").replace("de_", "").replace(/^./, (c) => c.toUpperCase()));
  const pct = (v) => (v == null ? "-" : `${v.toFixed ? v.toFixed(1) : v} %`);
  const conf = (c) => (c ? `<span class="conf ${esc(c)}">${esc(c)}</span>` : "");
  const words = (s) => esc(String(s ?? "").replaceAll("_", " "));


  const token = (document.querySelector('meta[name="stratmax-token"]') || {}).content || "";

  function whatsNew(o) {
    const m = o.form[0];
    const inbox = o.alerts.find((a) => a.inbox_new);
    const latest = m ? `<div class="card"><h2>Newest match</h2>
        <div class="big"><span class="pill ${m.won ? "W" : "L"}">${m.won ? "W" : "L"}</span> ${esc(m.score)}</div>
        <p>vs ${esc(m.opponent)} on ${mapName(m.map)} <img class="thumb" alt="" src="/api/radar/${encodeURIComponent(m.map)}" style="width:44px;height:26px;object-fit:cover;border-radius:3px;vertical-align:middle"></p>
        <p class="muted small">${esc(m.type || "no match type")}, ${esc(m.played_at || "")}</p>
        <p><a href="/replay?match=${encodeURIComponent(m.match_id)}">Replay</a> &middot; <a href="/players?o=mistakes&player=my%20team&match=${encodeURIComponent(m.match_id)}">Flagged moments</a> &middot; <a href="/team">All matches</a></p></div>`
      : '<div class="card"><h2>Newest match</h2><p class="muted">No matches of your team yet.</p></div>';
    const box = `<div class="card"><h2>Inbox</h2>${inbox
      ? `<div class="big">${inbox.inbox_new}</div><p>new demo file${inbox.inbox_new > 1 ? "s" : ""} waiting.</p><button id="importnow">Import now</button> <span id="importmsg" class="muted small"></span>`
      : '<p class="muted">Nothing new in the inbox.</p>'}
        <p class="muted small"><a href="/setup?o=inbox">Inbox folders</a> &middot; <a href="/setup?o=watch">Keep watching</a></p></div>`;
    const trend = `<div class="card wide"><h2>Form: team rating per match</h2><div id="trend"><p class="spin">Loading...</p></div>
      <p class="muted small">Rounds-weighted average of your players' rating in each of your last matches (oldest left). <a href="/team">Per player on My Team</a>.</p></div>`;
    const next = `<div class="card" id="nextcard"><h2>Next match</h2><div id="nextbox"><p class="spin small">Asking FACEIT...</p></div></div>`;
    return `<div class="cards">${latest}${next}${box}${trend}</div>`;
  }

  // --- Next match from FACEIT (D-124) ---------------------------------------------------------------------------------
  const when = (ts) => {
    if (!ts) return "time not set yet";
    const d = new Date(ts * 1000);
    return d.toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  };
  const opsLink = (o) => `/ops?team=${encodeURIComponent(o.name || "")}${o.faceit_team_id ? `&fid=${encodeURIComponent(o.faceit_team_id)}` : ""}`;
  async function post(path, body) {
    const r = await fetch(path, { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": token }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || r.statusText);
    return j;
  }
  function nextHtml(d) {
    if (!d.configured) return `<p class="muted">FACEIT is not connected: ${esc(d.why)}. <a href="/connections">Connections</a></p>`;
    const list = d.matches || [];
    const n = d.next || list[0];
    const head = n ? `<div class="big" style="font-size:22px">vs ${esc(n.opponent.name || "to be decided")}</div>
        <p>${esc(when(n.scheduled_ts))}${n.status === "ongoing" || n.status === "ready" || n.status === "voting" || n.status === "configuring" ? ' <span class="pill W">LIVE</span>' : ""}</p>
        <p class="muted small">${esc(n.competition || "")}${n.round ? `, round ${esc(n.round)}` : ""}${n.best_of ? `, Bo${esc(n.best_of)}` : ""}</p>
        <p>${n.opponent.name ? `<a href="${opsLink(n.opponent)}&tab=prep${n.best_of === 1 || n.best_of === 3 ? `&format=bo${n.best_of}` : ""}" title="Both map pools side by side and a veto walkthrough"><strong>Match prep</strong></a> &middot; <a href="${opsLink(n.opponent)}">Scout ${esc(n.opponent.name)} in The Ops</a> &middot; ` : ""}${n.faceit_url ? `<a href="${esc(n.faceit_url)}" target="_blank" rel="noopener">Match room</a>` : ""}
          ${n.source === "link" ? ` &middot; <button class="link" data-rm="${esc(n.faceit_match_id)}">remove</button>` : ""}</p>`
      : `<p class="muted">${esc(d.error || "No scheduled league match found on FACEIT.")}</p>`;
    const later = list.slice(1, 4).map((m) => `<li>${esc(when(m.scheduled_ts))}: vs <a href="${opsLink(m.opponent)}">${esc(m.opponent.name || "?")}</a></li>`).join("");
    return `${head}${later ? `<p class="muted small" style="margin-bottom:2px">After that:</p><ul class="small" style="margin-top:0">${later}</ul>` : ""}
      <form id="nextform" class="small" style="display:flex;gap:6px;margin-top:8px"><input id="nextlink" placeholder="Paste a FACEIT match room link" style="flex:1;min-width:0" aria-label="FACEIT match room link"><button>Add</button></form>
      <p id="nextmsg" class="muted small"></p>
      <p class="muted small">${(d.notes || []).map(esc).join(". ")}. ${esc(d.source || "")}.</p>`;
  }
  async function loadNext() {
    const box = $("nextbox");
    if (!box) return;
    let d;
    try { d = await (await fetch("/api/faceit/next")).json(); } catch (e) { box.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
    box.innerHTML = nextHtml(d);
    const f = $("nextform");
    if (f) f.onsubmit = async (e) => {
      e.preventDefault();
      const link = $("nextlink").value.trim();
      if (!link) return;
      $("nextmsg").textContent = "Checking the match on FACEIT...";
      try { await post("/api/faceit/next/add", { link }); loadNext(); }
      catch (err) { $("nextmsg").textContent = err.message; }
    };
    box.querySelectorAll("[data-rm]").forEach((b) => b.onclick = async () => {
      try { await post("/api/faceit/next/remove", { id: b.dataset.rm }); loadNext(); } catch (err) { $("nextmsg").textContent = err.message; }
    });
  }

  function wireNew() {
    const b = $("importnow");
    if (b) b.onclick = async () => {
      b.disabled = true;
      try {  // the same background import as the Demos page (D-127)
        const r = await fetch("/api/import/start", { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": token }, body: JSON.stringify({ kind: "inbox" }) });
        const body = await r.json();
        if (!r.ok) throw new Error(body.error || r.statusText);
        $("importmsg").innerHTML = 'Adding demos in the background (20 to 40 seconds per map). Progress and results: <a href="/demos">Demos</a>. You can leave this page.';
        const poll = setInterval(async () => {
          const st = await (await fetch("/api/import/status")).json();
          if (st.running) { $("importmsg").innerHTML = `Adding demos: ${st.done} of ${st.total ?? "?"} done. <a href="/demos">Progress on Demos</a>`; return; }
          clearInterval(poll);
          $("importmsg").innerHTML = `Done: ${(st.next || []).slice(0, 1).join(" ")} <a href="/demos">See them on Demos</a>`;
        }, 2000);
      } catch (e) { $("importmsg").textContent = e.message; b.disabled = false; }
    };
    fetch("/api/team/performance").then((r) => r.json()).then((d) => {
      if (!d.matches) { $("trend").innerHTML = `<p class="muted">${esc(d.error || "No matches yet.")}</p>`; return; }
      const last = d.matches.slice(-15), first = last.length ? last[0].i : 0;
      const pts = last.map((m) => {
        let w = 0, sum = 0;
        for (const p of d.players) {
          const q = p.points.find((x) => x.i === m.i);
          if (q && q.sm_rating != null) { w += q.rounds; sum += q.sm_rating * q.rounds; }
        }
        return { i: m.i - first, v: w ? Math.round((sum / w) * 100) / 100 : null, n: w, m };
      });
      SMChart.line($("trend"), {
        series: [{ name: "Team rating", color: SMChart.COLORS[0], points: pts }], xCount: last.length, height: 180,
        title: "Team rating per match", fmt: (v) => Math.round(v * 100) / 100,
        xLabel: (i) => mapName(pts[i] && pts[i].m.map).slice(0, 3),
        tipTitle: (i) => (pts[i] ? `${pts[i].m.played_at || ""} · ${mapName(pts[i].m.map)}` : ""),
        onClick: (i) => { if (pts[i]) location.href = `/replay?match=${encodeURIComponent(pts[i].m.match_id)}`; },
      });
    }).catch(() => { $("trend").innerHTML = '<p class="muted">The form trend could not load.</p>'; });
  }

  function alerts(list) {
    if (!list.length) return '<p class="muted">Nothing needs your attention.</p>';
    return `<ul class="alerts">${list.map((a) => `<li class="${esc(a.level)}"><span>${esc(a.text)}</span>` +
      (a.link ? `<a href="${esc(a.link)}">${esc(a.action || "Open")}</a>` : "") + "</li>").join("")}</ul>`;
  }

  // a win % drawn as a bar under its number (D-141 style; sides and buys since D-153)
  const winBar = (v) => (v == null ? "" : `<div class="bar mini"><span style="width:${Math.max(0, Math.min(100, v))}%"></span></div>`);
  function sideRow(label, s) {
    if (!s) return "";
    return `<tr><td>${label}</td><td class="num">${s.won} / ${s.rounds}</td><td class="num">${pct(s.win_pct)}${winBar(s.win_pct)}</td><td>${conf(s.confidence)}</td></tr>`;
  }

  function players(rows) {
    return `<table class="t"><tr><th>Player</th><th>Rounds</th><th>Rating</th><th>K/D</th><th>ADR</th><th>KAST</th><th></th></tr>` +
      rows.map((p) => `<tr><td><a href="/players?o=stats&player=${encodeURIComponent(p.name)}">${esc(p.name)}</a></td>` +
        `<td class="num">${p.rounds}</td><td class="num">${p.sm_rating ?? "-"}</td><td class="num">${p.kd ?? "-"}</td>` +
        `<td class="num">${p.adr ?? "-"}</td><td class="num">${pct(p.kast_pct)}</td><td>${conf(p.confidence)}</td></tr>`).join("") + "</table>";
  }

  function buys(by) {
    const order = ["pistol", "full_buy", "half_buy", "force", "bonus", "semi_eco", "full_eco"];
    return `<table class="t"><tr><th>Buy</th><th>Won</th><th>Win %</th><th></th></tr>` +
      order.filter((k) => by[k]).map((k) => `<tr><td>${words(k)}</td><td class="num">${by[k].won} / ${by[k].rounds}</td>` +
        `<td class="num">${pct(by[k].win_pct)}${winBar(by[k].win_pct)}</td><td>${conf(by[k].confidence)}</td></tr>`).join("") + "</table>";
  }

  function latest(m) {
    if (!m) return '<div class="card wide"><h2>Latest official match</h2><p class="muted">No official match of your team is stored yet. Set match types in Demos &gt; Library.</p></div>';
    const half = 12;
    const strip = m.rounds.map((r, i) => `<i class="${r.won ? "w" : "l"}${i === half || (i > 24 && (i - 24) % 3 === 0) ? " half" : ""}" title="Round ${r.round}: ${r.won ? "won" : "lost"} (${esc(r.side_won)}, ${esc(r.reason)})">${r.round}</i>`).join("");
    const fl = m.flagged;
    const flagged = fl && fl.total ? Object.entries(fl.by_type).map(([k, n]) => `${n} ${words(k)}`).join(", ") : "none";
    return `<div class="card wide"><h2>Latest official match</h2>
      <div class="big"><span class="pill ${m.won ? "W" : "L"}">${m.won ? "W" : "L"}</span> ${esc(m.score)} vs ${esc(m.opponent)}</div>
      <p class="muted">${mapName(m.map)}, ${esc(m.played_at)}${m.stand_ins.length ? `; stand-ins: ${esc(m.stand_ins.join(", "))}` : ""}.
        <a href="/demos?o=match&match=${encodeURIComponent(m.match_id)}">Match report</a> &middot; <a href="${esc(m.links.replay)}">Open the replay</a> &middot; <a href="${esc(m.links.heatmap)}">Heatmap</a> &middot;
        <a href="/players?o=mistakes&player=my%20team&match=${encodeURIComponent(m.match_id)}">Flagged moments</a></p>
      <div class="strip" aria-label="Rounds won and lost">${strip}</div>
      <div class="cards" style="margin-top:10px">
        <div><h2>By side</h2><table class="t"><tr><th>Side</th><th>Won</th><th>Win %</th><th></th></tr>${sideRow("CT", m.by_side.CT)}${sideRow("T", m.by_side.T)}</table>
          <h2>Openings and trades</h2><dl class="kv"><dt>Opening duels</dt><dd>${m.totals.opening_duels.won} won, ${m.totals.opening_duels.lost} lost (${pct(m.totals.opening_duels.win_pct)})</dd>
          <dt>Deaths traded</dt><dd>${pct(m.totals.deaths_traded_pct)}</dd><dt>Utility damage</dt><dd>${m.totals.utility_damage_per_round} per round</dd>
          <dt>Flagged moments</dt><dd>${esc(flagged)}</dd></dl></div>
        <div><h2>By buy</h2>${buys(m.by_buy_type)}</div>
        <div><h2>Players</h2>${players(m.players)}</div>
      </div></div>`;
  }

  function render(o) {
    if (o.setup_needed) {
      $("content").innerHTML = `<div id="setupstep"></div><h1>Welcome to StratMax</h1>${alerts(o.alerts)}`;
      return;
    }
    const t = o.team;
    $("content").innerHTML = `<div id="setupstep"></div>
      <h1>${esc(t.name)}</h1>
      <p class="sub">${esc(t.region)} &middot; ${esc(t.current_division)}, aiming for ${esc(t.target_division)} &middot;
        roster: ${o.roster.map((p) => esc(p.name) + (p.status !== "active" ? ` (${esc(p.status)})` : "")).join(", ")}</p>
      ${whatsNew(o)}
      ${o.alerts.length ? `<div class="card wide" style="margin-bottom:12px"><h2>Needs your attention</h2>${alerts(o.alerts)}</div>` : ""}
      <div id="ovcards">${cardsHtml(o)}</div>
      ${latest(o.latest_official)}`;
    wireSeason();
  }

  // All time or one season (D-145): one switch for the whole page, kept in this browser.
  const SEASON_KEY = "stratmax.overview.season";
  function seasonSwitch(v) {
    if (!v.seasons.length) return `<div class="tabs2 ovseason"><button class="on" disabled>All time</button><span class="muted small">No official match is linked to an ESEA season on FACEIT yet (Settings &gt; Connections &gt; FACEIT sync), so there is no season to pick.</span></div>`;
    const btn = (val, label, on, title) => `<button data-season="${val}" class="${on ? "on" : ""}" title="${esc(title)}">${esc(label)}</button>`;
    return `<div class="tabs2 ovseason" role="group" aria-label="Which matches the cards count">` +
      btn("all", "All time", v.all_time, "Every stored match of your team (official, scrims, ...); the record counts official matches") +
      v.seasons.map((n) => btn(n, `Season ${n}${n === v.current ? " (current)" : ""}`, !v.all_time && v.season === n, `Your official matches of ESEA season ${n}`)).join("") +
      `<span class="muted small">${v.matches} match${v.matches === 1 ? "" : "es"} counted</span></div>`;
  }
  function wireSeason() {
    document.querySelectorAll(".ovseason button[data-season]").forEach((b) => b.onclick = () => {
      try { localStorage.setItem(SEASON_KEY, b.dataset.season); } catch (e) { /* blocked: the switch still works */ }
      loadCards(b.dataset.season);
    });
  }
  async function loadCards(season) {
    const box = $("ovcards");
    box.style.opacity = "0.5";
    try {
      const r = await fetch(`/api/overview?season=${encodeURIComponent(season)}`);
      const o = await r.json();
      if (!r.ok) throw new Error(o.error || r.statusText);
      box.innerHTML = cardsHtml(o);
      wireSeason();
    } catch (e) { box.insertAdjacentHTML("afterbegin", `<p class="err">${esc(e.message)}</p>`); }
    finally { box.style.opacity = ""; }
  }

  function cardsHtml(o) {
    const r = o.record, s = o.stats, v = o.view;
    const form = o.form.map((f) => `<a class="pill ${f.won ? "W" : "L"}" href="/replay?match=${encodeURIComponent(f.match_id)}" title="${esc(f.score)} vs ${esc(f.opponent)} on ${mapName(f.map)} (${esc(f.type)}, ${esc(f.played_at)})">${f.won ? "W" : "L"}</a>`).join(" ");
    const se = r.season;  // the Record card: official matches of the current season (D-142)
    const stages = Object.entries(se.by_stage).filter(([k]) => k !== "unknown").map(([k, v]) => `${esc(k)} ${v.won}-${v.matches - v.won}`).join(", ");
    const types = Object.entries(r.by_type).map(([k, v]) => `${v.matches} ${esc(k)} (${v.won}-${v.matches - v.won})`).join(", ");
    const maps = o.maps.map((m) => `<tr><td style="white-space:nowrap">${m.pool_rank ? `#${m.pool_rank} ` : ""}${mapName(m.map)}</td><td class="num">${m.matches}</td>` +
      `<td class="num">${m.won}-${m.matches - m.won}</td>` +
      // the bar sits under its percentage, so the table fits the card (D-141)
      `<td class="num">${pct(m.round_win_pct)}<div class="bar mini"><span style="width:${Math.min(100, m.round_win_pct || 0)}%"></span></div></td><td>${m.rounds ? conf(m.confidence) : ""}</td></tr>`).join("");
    return `${seasonSwitch(v)}
      <div class="cards">
        <div class="card"><h2>${se.season ? `Record: season ${se.season}` : "Record: official matches, all time"}</h2><div class="big">${se.won}-${se.lost}</div>
          <p class="muted">${se.played} official match${se.played === 1 ? "" : "es"}${se.season ? ` in ESEA season ${se.season}` : ""}${stages ? `: ${stages}` : ""}.
          ${se.season || v.seasons.length ? "" : "No official match is linked to an ESEA season on FACEIT yet, so every official match counts. "}All stored: ${r.matches} matches; ${types}.</p>
          <h2>Last ${o.form.length}${se.season ? ` of season ${se.season}` : " official"}</h2><div>${form || '<span class="muted">none yet</span>'}</div></div>
        ${s ? `<div class="card"><h2>Rounds</h2><div class="big">${pct(s.rounds.win_pct)}</div><p class="muted">${s.rounds.won} of ${s.rounds.total} rounds won ${conf(s.rounds.confidence)}</p>
          <table class="t"><tr><th>Side</th><th>Won</th><th>Win %</th><th></th></tr>${sideRow("CT", s.by_side.CT)}${sideRow("T", s.by_side.T)}</table>
          <dl class="kv" style="margin-top:8px"><dt>Opening duels</dt><dd>${pct(s.totals.opening_duels.win_pct)} won (n ${s.totals.opening_duels.n})</dd>
          <dt>Deaths traded</dt><dd>${pct(s.totals.deaths_traded_pct)}</dd></dl></div>` : ""}
        <div class="card fit"><h2>Maps${v.all_time ? "" : `: season ${v.season}`}</h2><table class="t"><tr><th>Map</th><th title="Matches played">Played</th><th>W-L</th><th title="Rounds won">Rounds</th><th title="Confidence">Conf.</th></tr>${maps}</table></div>
        ${s ? `<div class="card"><h2>By buy</h2>${buys(s.by_buy_type)}</div>` : ""}
        ${s ? `<div class="card wide"><h2>Players (${v.all_time ? "all your stored matches" : `official matches of season ${v.season}`})</h2>${players(s.players)}<p class="muted small">${esc(s.scope)}; ${s.sample.rounds} rounds, ${s.sample.matches} matches.</p></div>` : `<div class="card wide"><h2>Players</h2><p class="muted">No stored rounds of your team in these matches.</p></div>`}
      </div>
      <ul class="notes muted small">${o.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>`;
  }

  // The Next step card (D-131): the first setup step not done yet; it changes as steps get done, and goes away at the end.
  async function loadSetup() {
    const el = $("setupstep");
    if (!el) return;
    let d;
    try { d = await (await fetch("/api/setup/next")).json(); } catch (e) { return; }
    const st = d.step;
    if (!st) { el.innerHTML = ""; return; }
    const dots = d.steps.map((x) => `<span class="ss-dot ${x.done ? "done" : x.skipped ? "skip" : x.id === st.id ? "now" : ""}" title="${esc(x.title)}${x.done ? ": done" : x.skipped ? ": skipped" : ""}"></span>`).join("");
    el.innerHTML = `<div class="card wide setupstep"><div class="ss-head"><h2>Next step ${st.number} of ${d.total}: ${esc(st.title)}</h2><div class="ss-dots">${dots}</div></div>
      <p>${esc(st.text)}</p>
      <div class="dm-row"><a class="btn primary" href="${esc(st.link)}">${esc(st.action)}</a>
        ${st.can_skip ? `<button id="ssskip" title="Leave this step for now; the card moves on to the next one">Skip this step</button>` : ""}
        <span class="muted small">This card moves on by itself once the step is done.</span></div></div>`;
    if ($("ssskip")) $("ssskip").onclick = async () => {
      try {
        await fetch("/api/setup/skip", { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": token }, body: JSON.stringify({ step: st.id }) });
      } finally { loadSetup(); }
    };
  }

  let firstSeason = "current";
  try { firstSeason = localStorage.getItem(SEASON_KEY) || "current"; } catch (e) { /* blocked */ }
  const first = (s) => fetch(`/api/overview?season=${encodeURIComponent(s)}`);
  first(firstSeason).then((r) => (r.ok || firstSeason === "current" ? r : first("current"))).then(async (r) => {
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    $("status").textContent = "";
    render(body);
    loadSetup();
    if (!body.setup_needed) { wireNew(); loadNext(); }
  }).catch((e) => { $("status").textContent = ""; $("content").innerHTML = `<p class="err">${esc(e.message)}</p>`; });
})();
