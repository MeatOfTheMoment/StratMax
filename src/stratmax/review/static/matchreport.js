// Match report (Phase 15, D-145): Demos > Match report. One stored match: score flow, swing rounds, both teams'
// players, buys and economy, flagged moments and the strat board plays recognised; Save as PDF.
// Opened as /demos?o=match&match=ID (My Team's match history links here).
"use strict";
(() => {
  const TOKEN = (document.querySelector('meta[name="stratmax-token"]') || {}).content || "";
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const words = (s) => esc(String(s ?? "").replaceAll("_", " "));
  const mapName = (m) => esc(String(m || "").replace("de_", "").replace(/^./, (c) => c.toUpperCase()));
  const pct = (v) => (v == null ? "-" : `${v} %`);
  const conf = (c) => (c ? `<span class="conf ${esc(c)}">${esc(c)}</span>` : "");
  const money = (v) => (v == null ? "-" : `$${Number(v).toLocaleString("en-US")}`);
  const KIND = { pistol: "Pistol", conversion: "Conversion", broke_pistol: "Broke the pistol", upset: "Upset", streak_break: "Streak break", match_point: "Match point" };

  async function post(url, data) {
    const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": TOKEN }, body: JSON.stringify(data) });
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    return body;
  }

  async function picker(el, current) {
    let items = [];
    try {
      const d = await (await fetch("/api/demos/stored?sort=played&desc=1&limit=500")).json();
      items = d.items || [];
    } catch (e) { /* the box still takes an id */ }
    const opt = (m) => `<option value="${esc(m.match_id)}"${m.match_id === current ? " selected" : ""}>${esc((m.played_at || "").slice(0, 10))} · ${mapName(m.map)} · ${esc(m.team_a)} ${m.score_a}-${m.score_b} ${esc(m.team_b)}${m.match_type ? ` (${esc(m.match_type)})` : ""}${m.scopes.some((s) => s.startsWith("benchmark")) ? " · benchmark" : ""}</option>`;
    const mine = items.filter((m) => m.scopes.includes("my_team"));
    const rest = items.filter((m) => !m.scopes.includes("my_team"));
    el.innerHTML = `<div class="card wide"><div class="dm-row"><label>Match <select id="mrpick" style="max-width:640px"><option value="">Pick a stored match</option>
      ${mine.length ? `<optgroup label="Your team">${mine.map(opt).join("")}</optgroup>` : ""}${rest.length ? `<optgroup label="Other matches">${rest.map(opt).join("")}</optgroup>` : ""}</select></label></div>
      <div id="mrbody">${current ? '<p class="spin">Building the report...</p>' : '<p class="muted">Pick a match to see its report.</p>'}</div></div>`;
    document.getElementById("mrpick").onchange = (e) => {
      const u = new URL(location.href);
      u.searchParams.set("match", e.target.value);
      window.history.replaceState(null, "", u);
      load(e.target.value);
    };
  }

  function flowStrip(flow, names) {
    const cells = flow.map((r, i) => {
      const half = i > 0 && r.side !== flow[i - 1].side;
      return `<i class="${r.won ? "w" : "l"}${half ? " half" : ""}" title="Round ${r.round} (${esc(r.side || "?")}): ${r.won ? esc(names.us) : esc(names.them)} won, ${words(r.reason)}; ${r.score[0]}-${r.score[1]}">${r.round}</i>`;
    }).join("");
    return `<div class="strip" aria-label="Rounds won and lost">${cells}</div>`;
  }

  function flowChart(flow) {  // the score difference after each round, as a small line
    if (!flow.length) return "";
    const w = 640, h = 90, n = flow.length, max = Math.max(3, ...flow.map((r) => Math.abs(r.score[0] - r.score[1])));
    const x = (i) => 8 + (i * (w - 16)) / Math.max(1, n - 1), y = (d) => h / 2 - (d / max) * (h / 2 - 8);
    const pts = flow.map((r, i) => `${x(i).toFixed(1)},${y(r.score[0] - r.score[1]).toFixed(1)}`).join(" ");
    return `<svg viewBox="0 0 ${w} ${h}" class="mrchart" role="img" aria-label="Score difference after each round">
      <line x1="0" x2="${w}" y1="${h / 2}" y2="${h / 2}" class="axis"/><polyline points="${pts}" class="line"/>
      ${flow.map((r, i) => `<circle cx="${x(i).toFixed(1)}" cy="${y(r.score[0] - r.score[1]).toFixed(1)}" r="3" class="${r.won ? "w" : "l"}"><title>Round ${r.round}: ${r.score[0]}-${r.score[1]}</title></circle>`).join("")}</svg>`;
  }

  function players(t) {
    if (t.missing) return `<p class="muted">${esc(t.missing)}</p>`;
    return `<table class="t"><tr><th>Player</th><th>Rounds</th><th>K/D</th><th>ADR</th><th>KAST</th><th>Rating</th><th title="Opening duels taken">Openings</th></tr>` +
      t.players.map((p) => `<tr><td>${esc(p.name)}</td><td class="num">${p.rounds}</td><td class="num">${p.kd ?? "-"}</td><td class="num">${p.adr}</td><td class="num">${p.kast_pct} %</td><td class="num">${p.sm_rating}</td><td class="num">${p.opening_attempts}</td></tr>`).join("") + "</table>" +
      `<dl class="kv" style="margin-top:6px"><dt>Opening duels</dt><dd>${t.totals.opening_duels.won} won, ${t.totals.opening_duels.lost} lost</dd><dt>Deaths traded</dt><dd>${pct(t.totals.deaths_traded_pct)}</dd><dt>Utility damage</dt><dd>${t.totals.utility_damage_per_round} per round</dd></dl>`;
  }

  function buyTable(a, b, names) {
    const order = ["pistol", "full_buy", "half_buy", "force", "bonus", "semi_eco", "full_eco", "unknown"];
    const cell = (x) => (x ? `${x.won} / ${x.rounds} <span class="muted small">(${x.win_pct} %)</span>` : "-");
    return `<table class="t"><tr><th>Buy</th><th>${esc(names.us)}: won</th><th>${esc(names.them)}: won</th></tr>` +
      order.filter((k) => a[k] || b[k]).map((k) => `<tr><td>${words(k)}</td><td class="num">${cell(a[k])}</td><td class="num">${cell(b[k])}</td></tr>`).join("") + "</table>";
  }

  function render(r) {
    const m = r.match, names = { us: m.us, them: m.them };
    const replay = (rn, t) => `/replay?match=${encodeURIComponent(m.match_id)}&round=${rn}${t != null ? `&t=${t}` : ""}`;
    const rows = r.score_flow.map((x) => `<tr class="${x.won ? "won" : "lost"}"><td class="num"><a href="${replay(x.round)}">${x.round}</a></td><td>${esc(x.side || "-")}</td>
      <td><span class="pill ${x.won ? "W" : "L"}">${x.won ? "W" : "L"}</span></td><td class="num">${x.score[0]}-${x.score[1]}</td>
      <td>${words(x.our_buy)} <span class="muted small">${money(x.our_equipment)}</span></td><td>${words(x.their_buy)} <span class="muted small">${money(x.their_equipment)}</span></td>
      <td>${x.opening ? esc(x.opening === "us" ? names.us : names.them) : "-"}</td><td class="small">${words(x.reason)}${x.bomb_planted ? " · planted" : ""}</td></tr>`).join("");
    const swings = r.swing_rounds.map((s) => `<li><a href="${replay(s.round)}">Round ${s.round}</a> <span class="tag ${s.for === "us" ? "won" : "lost"}">${esc(KIND[s.kind] || words(s.kind))}</span> ${esc(s.why)}</li>`).join("");
    const mk = r.mistakes;
    const moments = mk.missing ? `<p class="muted">${esc(mk.missing)}</p>` : mk.moments.length
      ? `<p class="muted small">${mk.total} moments: ${Object.entries(mk.by_type).map(([k, n]) => `${n} ${words(k)}`).join(", ")}.</p><table class="t"><tr><th>Round</th><th>Player</th><th>What</th><th></th></tr>` +
        mk.moments.map((x) => `<tr><td class="num">${x.round}</td><td>${esc(x.player || "")}</td><td class="small"><b>${words(x.type)}</b>: ${esc(x.explanation)}</td><td><a href="${esc(x.replay)}">replay</a></td></tr>`).join("") + "</table>"
      : '<p class="muted">No flagged moments.</p>';
    const pl = r.plays;
    const plays = pl.missing ? `<p class="muted">${esc(pl.missing)}</p>` : pl.recognised.length
      ? `<ul>${pl.recognised.map((x) => `<li><a href="${replay(x.round)}">Round ${x.round}</a> (${esc(x.side)}): ${esc(x.play)} <span class="muted small">score ${x.score}</span>${x.won ? " · won" : " · lost"}</li>`).join("")}</ul>`
      : `<p class="muted">None of the strat board plays matched a round (${pl.rounds_checked} rounds checked).</p>`;
    const fb = r.economy.failed_buys;
    const failed = fb.missing ? `<p class="muted small">${esc(fb.missing)}</p>` : fb.length
      ? `<p class="small">Our failed buys: ${fb.map((x) => `round ${x.round_num} (${words(x.kind)}, ${words(x.buy_type)} vs ${words(x.opp_buy_type)})`).join("; ")}.</p>` : '<p class="muted small">No failed buys.</p>';
    return `<div class="mrhead"><div><div class="big"><span class="pill ${m.won ? "W" : "L"}">${m.won ? "W" : "L"}</span> ${esc(m.us)} ${esc(m.score)} ${esc(m.them)}</div>
        <p class="muted">${mapName(m.map)} · ${esc(m.played_at || "date unknown")}${m.type ? ` · ${esc(m.type)}` : ""}${m.competition ? ` · ${esc(m.competition)}` : ""}${m.my_team ? "" : " · your team is not in this match"}</p>
        <p><a href="${esc(m.links.replay)}">Open the replay</a> &middot; <a href="${esc(m.links.heatmap)}">Heatmap</a>${m.faceit_url ? ` &middot; <a href="${esc(m.faceit_url)}" target="_blank" rel="noopener">FACEIT match room</a>` : ""}</p></div>
        <div class="dm-row"><button id="mrpdf" class="primary">Save as PDF</button>
          <label class="check small" title="GIFs of the last 20 seconds of up to four swing rounds (upsets, streak breaks, match point); the PDF shows their first frame and the GIFs are kept in the exports/clips folder"><input type="checkbox" id="mrclips"> with clips</label>
          <span id="mrpdfmsg" class="muted small"></span></div></div>
      <h3>Score flow</h3>${flowStrip(r.score_flow, names)}${flowChart(r.score_flow)}
      <p class="muted small">Above the line: ${esc(names.us)} ahead. Click a round number to open it in the replay.</p>
      <h3>Swing rounds</h3>${swings ? `<ul class="mrswing">${swings}</ul>` : '<p class="muted">None.</p>'}
      <div class="cards" style="margin-top:10px"><div class="card"><h3>${esc(names.us)}</h3>${players(r.teams.us)}</div><div class="card"><h3>${esc(names.them)}</h3>${players(r.teams.them)}</div></div>
      <h3>Buys and economy</h3>${buyTable(r.economy.us_by_buy, r.economy.them_by_buy, names)}${failed}
      <details><summary>Every round</summary><table class="t"><tr><th>Round</th><th>Side</th><th></th><th>Score</th><th>${esc(names.us)}: buy</th><th>${esc(names.them)}: buy</th><th>Opening</th><th>How</th></tr>${rows}</table></details>
      <h3>Flagged moments</h3>${moments}
      <h3>Plays recognised</h3>${plays}
      <ul class="notes muted small">${r.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>`;
  }

  async function load(mid) {
    const box = document.getElementById("mrbody");
    if (!mid) { box.innerHTML = '<p class="muted">Pick a match to see its report.</p>'; return; }
    box.innerHTML = '<p class="spin">Building the report...</p>';
    try {
      const res = await fetch(`/api/match/report?match=${encodeURIComponent(mid)}`);
      const r = await res.json();
      if (!res.ok) throw new Error(r.error || res.statusText);
      box.innerHTML = render(r);
      document.getElementById("mrpdf").onclick = async (e) => {
        const msg = document.getElementById("mrpdfmsg");
        e.target.disabled = true;
        msg.textContent = "Making the PDF...";
        try {
          const d = await post("/api/match/report/pdf", { match: mid, clips: document.getElementById("mrclips").checked });
          msg.innerHTML = `Saved <b>${esc(d.file)}</b>: <a href="/api/ai/file/${encodeURIComponent(d.file)}" target="_blank" rel="noopener">Open</a> · <a href="#" id="mrreveal">Show in folder</a>`;
          document.getElementById("mrreveal").onclick = (ev) => { ev.preventDefault(); post("/api/prep/reveal", { name: d.file }).catch(() => {}); };
        } catch (err) { msg.textContent = err.message; }
        finally { e.target.disabled = false; }
      };
    } catch (e) { box.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
  }

  async function mount(el) {
    const mid = new URLSearchParams(location.search).get("match") || "";
    await picker(el, mid);
    if (mid) load(mid);
  }

  window.STRATMAX_CARDS = { ...(window.STRATMAX_CARDS || {}), match_report: mount };
})();
