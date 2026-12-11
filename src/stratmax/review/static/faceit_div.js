// FACEIT divisions (D-130): a division preset's seasons on FACEIT, its teams with a target switch (the preset's
// want-list targets) and one team's matches with match room links. FACEIT's scoreboard view only.
// Shown on its own (Benchmarks > FACEIT divisions) or inside the Benchmarks page's Teams card (D-131):
// window.STRATMAX_FACEIT_DIV(el, {preset, embedded: true, onTarget}).
"use strict";
(() => {
  const TOKEN = document.querySelector('meta[name="stratmax-token"]').content;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  async function post(url, data) {
    const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": TOKEN }, body: JSON.stringify(data) });
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    return body;
  }

  function teamCard(t, embedded) {
    const h = embedded ? "h3" : "h2";
    if (!t) return `<${h}>Matches</${h}><p class="muted">Click a team to see its matches this season, with the maps and a link to each match room.</p>`;
    const rows = t.matches.map((m) => `<tr><td class="nw">${esc((m.date || "").slice(0, 10))}</td><td>${esc(m.opponent || "-")}</td>
      <td class="small">${esc(m.stage)}</td><td><span class="pill ${m.result === "win" ? "W" : "L"}">${m.result === "win" ? "W" : "L"}</span></td>
      <td class="small">${m.maps.map((x) => `<span class="${x.won ? "won" : "lost"}">${esc(x.map.replace("de_", ""))}</span>`).join(", ") || (m.demo ? "" : '<span class="muted">no demo (forfeit?)</span>')}</td>
      <td class="nw">${m.stored_match ? `<a href="/replay?match=${encodeURIComponent(m.stored_match)}">stored</a>` : ""}
        ${m.match_room ? ` <a href="${esc(m.match_room)}" target="_blank" rel="noopener" title="Match room: the demo can be downloaded there">FACEIT</a>` : ""}</td></tr>`).join("");
    return `<${h}>${esc(t.name)}: matches</${h}>
      <p class="muted small">Newest first. Download a demo in its match room, put it in this preset's benchmark inbox
        folder, then take new downloads; StratMax links it to FACEIT on import.</p>
      ${rows ? `<div class="dm-scroll"><table class="t dm-table"><tr><th>Date</th><th>Against</th><th>Stage</th><th></th><th>Maps</th><th></th></tr>${rows}</table></div>` : '<p class="muted">No finished matches.</p>'}`;
  }

  function mount(root, opts = {}) {
    const embedded = !!opts.embedded;
    let preset = opts.preset || "", season = "", team = "";
    const q = (sel) => root.querySelector(sel);

    async function load(msg) {
      if (!root.innerHTML) root.innerHTML = '<p class="spin">Asking FACEIT (the first look can take 10 to 30 seconds)...</p>';
      else { const b = q(".fd-busy"); if (b) b.textContent = "Asking FACEIT..."; }
      let d;
      try { d = await (await fetch(`/api/faceit/division?${new URLSearchParams({ preset, season, team })}`)).json(); }
      catch (e) { root.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
      if (!d.configured) { root.innerHTML = `<p class="muted">${esc(d.why)}</p>`; return; }
      preset = d.preset || preset || (d.presets[0] || {}).id || "";
      season = d.season ?? "";
      const presetSel = embedded ? "" : `<label class="dm-lab">Preset <select class="fd-preset">${d.presets.map((p) => `<option value="${esc(p.id)}"${p.id === preset ? " selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>`;
      const seasonSel = (d.seasons || []).length ? `<label class="dm-lab">Season <select class="fd-season">${d.seasons.map((s) => `<option value="${s}"${s === d.season ? " selected" : ""}>Season ${s}</option>`).join("")}</select></label>` : "";
      const controls = `<p class="muted small">${esc(d.source || "from FACEIT, scoreboard only")}. ${esc((d.notes || [])[0] || "")}</p>
        <div class="dm-row">${presetSel}${seasonSel}
          <label class="dm-lab" style="flex:1">Add a championship of this division: paste a match room link from it
            <input class="fd-link" placeholder="https://www.faceit.com/en/cs2/room/1-..." style="width:100%"></label>
          <button class="fd-add" style="align-self:flex-end">Add</button></div>
        <p class="small fd-msg">${msg ? `<span class="won">${esc(msg)}</span>` : ""}${d.error ? `<span class="err">${esc(d.error)}</span>` : ""}</p>
        <p class="muted small fd-busy"></p>`;
      const head = embedded ? controls : `<div class="card"><h2>FACEIT divisions</h2>${controls}</div>`;
      if (!d.season) {
        root.innerHTML = head + (d.error ? "" : `<p class="muted">No championship of ${esc(d.name || preset)} found yet.
          Paste a match room link of any match in this division above (for example from the division's standings on faceit.com).</p>`);
        wire();
        return;
      }
      const champs = d.championships.map((c) => `<tr><td>${esc(c.name)}</td><td>${esc(c.stage)}</td>
        <td class="num">${c.matches ?? '<span class="err">-</span>'}</td><td class="small muted">${esc(c.from)}${c.note ? `<div class="err">${esc(c.note)}</div>` : ""}${c.error ? `<div class="err">${esc(c.error)}</div>` : ""}</td></tr>`).join("");
      const teams = d.teams.map((t, i) => `<tr${t.team_id === (d.team || {}).team_id ? ' class="dm-new"' : ""}><td class="num">${i + 1}</td>
        <td><button class="dm-sort" data-team="${esc(t.team_id)}" title="Show this team's matches">${esc(t.name)}</button></td>
        <td class="num nw">${t.won}-${t.lost}</td><td class="num">${t.played}</td><td class="num">${t.stored || ""}</td>
        <td><label class="small"><input type="checkbox" data-target="${esc(t.name)}"${t.target ? " checked" : ""}> target</label></td></tr>`).join("");
      const h = embedded ? "h3" : "h2";
      const teamsBox = `<${h}>Season ${d.season}: teams</${h}>
        <p class="muted small">Record across the season's championships found below. "Stored" counts their matches you
          have as demos. Tick <b>target</b> for the teams you want demos of: with the preset's target maps they make up
          the list of what to download${embedded ? " (next cards)" : " (Benchmarks page)"}.</p>
        <div class="dm-scroll"><table class="t dm-table"><tr><th class="num">#</th><th>Team</th><th class="num">W-L</th><th class="num">Played</th><th class="num">Stored</th><th></th></tr>${teams}</table></div>
        <details${embedded ? "" : " open"}><summary class="small">Championships found (${d.championships.length})</summary>
          <table class="t dm-table"><tr><th>Name</th><th>Stage</th><th class="num">Matches</th><th>Found in</th></tr>${champs}</table></details>`;
      root.innerHTML = head + (embedded
        ? `<div class="dm-two"><div>${teamsBox}</div><div class="fd-team">${teamCard(d.team, true)}</div></div>`
        : `<div class="dm-two"><div class="card">${teamsBox}</div><div class="card fd-team">${teamCard(d.team, false)}</div></div>`);
      wire();
    }

    function wire() {
      if (q(".fd-preset")) q(".fd-preset").onchange = () => { preset = q(".fd-preset").value; season = team = ""; root.innerHTML = ""; load(); };
      if (q(".fd-season")) q(".fd-season").onchange = () => { season = q(".fd-season").value; team = ""; load(); };
      q(".fd-add").onclick = async () => {
        const link = q(".fd-link").value.trim();
        if (!link) return;
        q(".fd-msg").innerHTML = '<span class="muted">checking the link with FACEIT...</span>';
        try {
          const r = await post("/api/faceit/division/link", { preset, link });
          season = String(r.season); team = "";
          load(`Added ${r.added}.`);
        } catch (e) { q(".fd-msg").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
      };
      root.querySelectorAll("button[data-team]").forEach((b) => (b.onclick = () => { team = b.dataset.team; load(); }));
      root.querySelectorAll("input[data-target]").forEach((c) => (c.onchange = async () => {
        try {
          await post("/api/faceit/division/target", { preset, team: c.dataset.target, on: c.checked });
          q(".fd-msg").innerHTML = `<span class="won">${c.checked ? "Added" : "Removed"} ${esc(c.dataset.target)} ${c.checked ? "to" : "from"} the target teams.</span>`;
          if (opts.onTarget) opts.onTarget();
        } catch (e) { c.checked = !c.checked; q(".fd-msg").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
      }));
    }

    root.innerHTML = "";
    load();
    return { showTeam: (name) => { team = name; load(); } };
  }

  window.STRATMAX_FACEIT_DIV = mount;
  window.STRATMAX_CARDS = { ...(window.STRATMAX_CARDS || {}), faceit_div: (el) => mount(el) };
})();
