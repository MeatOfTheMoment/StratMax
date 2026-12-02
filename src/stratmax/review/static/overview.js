// The StratMax Overview (Phase 12b, D-111): your team at a glance, alerts and the latest official match.
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const mapName = (m) => esc(String(m || "").replace("de_", "").replace(/^./, (c) => c.toUpperCase()));
  const pct = (v) => (v == null ? "-" : `${v.toFixed ? v.toFixed(1) : v} %`);
  const conf = (c) => (c ? `<span class="conf ${esc(c)}">${esc(c)}</span>` : "");
  const words = (s) => esc(String(s ?? "").replaceAll("_", " "));

  function alerts(list) {
    if (!list.length) return '<p class="muted">Nothing needs your attention.</p>';
    return `<ul class="alerts">${list.map((a) => `<li class="${esc(a.level)}"><span>${esc(a.text)}</span>` +
      (a.link ? `<a href="${esc(a.link)}">${esc(a.action || "Open")}</a>` : "") + "</li>").join("")}</ul>`;
  }

  function sideRow(label, s) {
    if (!s) return "";
    return `<tr><td>${label}</td><td class="num">${s.won} / ${s.rounds}</td><td class="num">${pct(s.win_pct)}</td><td>${conf(s.confidence)}</td></tr>`;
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
        `<td class="num">${pct(by[k].win_pct)}</td><td>${conf(by[k].confidence)}</td></tr>`).join("") + "</table>";
  }

  function latest(m) {
    if (!m) return '<div class="card wide"><h2>Latest official match</h2><p class="muted">No official match of your team is stored yet. Set match types under Demos and inbox.</p></div>';
    const half = 12;
    const strip = m.rounds.map((r, i) => `<i class="${r.won ? "w" : "l"}${i === half || (i > 24 && (i - 24) % 3 === 0) ? " half" : ""}" title="Round ${r.round}: ${r.won ? "won" : "lost"} (${esc(r.side_won)}, ${esc(r.reason)})">${r.round}</i>`).join("");
    const fl = m.flagged;
    const flagged = fl && fl.total ? Object.entries(fl.by_type).map(([k, n]) => `${n} ${words(k)}`).join(", ") : "none";
    return `<div class="card wide"><h2>Latest official match</h2>
      <div class="big"><span class="pill ${m.won ? "W" : "L"}">${m.won ? "W" : "L"}</span> ${esc(m.score)} vs ${esc(m.opponent)}</div>
      <p class="muted">${mapName(m.map)}, ${esc(m.played_at)}${m.stand_ins.length ? `; stand-ins: ${esc(m.stand_ins.join(", "))}` : ""}.
        <a href="${esc(m.links.replay)}">Open the replay</a> &middot; <a href="${esc(m.links.heatmap)}">Heatmap</a> &middot;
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
      $("content").innerHTML = `<h1>Welcome to StratMax</h1>${alerts(o.alerts)}`;
      return;
    }
    const t = o.team, r = o.record, s = o.stats;
    const form = o.form.map((f) => `<a class="pill ${f.won ? "W" : "L"}" href="/replay?match=${encodeURIComponent(f.match_id)}" title="${esc(f.score)} vs ${esc(f.opponent)} on ${mapName(f.map)} (${esc(f.type)}, ${esc(f.played_at)})">${f.won ? "W" : "L"}</a>`).join(" ");
    const types = Object.entries(r.by_type).map(([k, v]) => `${v.matches} ${esc(k)} (${v.won}-${v.matches - v.won})`).join(", ");
    const maps = o.maps.map((m) => `<tr><td>${m.pool_rank ? `#${m.pool_rank} ` : ""}${mapName(m.map)}</td><td class="num">${m.matches}</td>` +
      `<td class="num">${m.won}-${m.matches - m.won}</td><td class="num">${pct(m.round_win_pct)}</td>` +
      `<td><div class="bar"><span style="width:${m.round_win_pct || 0}%"></span></div></td><td>${m.rounds ? conf(m.confidence) : ""}</td></tr>`).join("");
    $("content").innerHTML = `
      <h1>${esc(t.name)}</h1>
      <p class="sub">${esc(t.region)} &middot; ${esc(t.current_division)}, aiming for ${esc(t.target_division)} &middot;
        roster: ${o.roster.map((p) => esc(p.name) + (p.status !== "active" ? ` (${esc(p.status)})` : "")).join(", ")}</p>
      <div class="card wide" style="margin-bottom:12px"><h2>Needs your attention</h2>${alerts(o.alerts)}</div>
      <div class="cards">
        <div class="card"><h2>Record</h2><div class="big">${r.won}-${r.lost}</div><p class="muted">${r.matches} matches stored: ${types}</p>
          <h2>Last ${o.form.length}</h2><div>${form || '<span class="muted">none yet</span>'}</div></div>
        ${s ? `<div class="card"><h2>Rounds</h2><div class="big">${pct(s.rounds.win_pct)}</div><p class="muted">${s.rounds.won} of ${s.rounds.total} rounds won ${conf(s.rounds.confidence)}</p>
          <table class="t"><tr><th>Side</th><th>Won</th><th>Win %</th><th></th></tr>${sideRow("CT", s.by_side.CT)}${sideRow("T", s.by_side.T)}</table>
          <dl class="kv" style="margin-top:8px"><dt>Opening duels</dt><dd>${pct(s.totals.opening_duels.win_pct)} won (n ${s.totals.opening_duels.n})</dd>
          <dt>Deaths traded</dt><dd>${pct(s.totals.deaths_traded_pct)}</dd></dl></div>` : ""}
        <div class="card"><h2>Maps</h2><table class="t"><tr><th>Map</th><th>Matches</th><th>W-L</th><th>Rounds won</th><th></th><th></th></tr>${maps}</table></div>
        ${s ? `<div class="card"><h2>By buy</h2>${buys(s.by_buy_type)}</div>` : ""}
        ${s ? `<div class="card wide"><h2>Players (all your stored matches)</h2>${players(s.players)}<p class="muted small">${esc(s.scope)}; ${s.sample.rounds} rounds, ${s.sample.matches} matches.</p></div>` : ""}
      </div>
      ${latest(o.latest_official)}
      <ul class="notes muted small">${o.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>`;
  }

  fetch("/api/overview").then(async (r) => {
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    $("status").textContent = "";
    render(body);
  }).catch((e) => { $("status").textContent = ""; $("content").innerHTML = `<p class="err">${esc(e.message)}</p>`; });
})();
