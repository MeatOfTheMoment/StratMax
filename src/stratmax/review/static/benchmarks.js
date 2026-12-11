// The Benchmarks page (D-131): the whole benchmark job for one preset as numbered cards, in the order it is done.
// 1. the preset, 2. its teams, 3. its maps, 4. still to download, 5. its inbox folder, 6. refresh.
"use strict";
(() => {
  const TOKEN = document.querySelector('meta[name="stratmax-token"]').content;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const mapName = (m) => String(m || "").replace("de_", "").replace(/^./, (c) => c.toUpperCase());
  const $ = (id) => document.getElementById(id);
  let root = null, preset = new URLSearchParams(location.search).get("preset") || "", data = null, teamsView = null;

  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": TOKEN }, body: JSON.stringify(body) });
    const out = await r.json();
    if (!r.ok) throw new Error(out.error || r.statusText);
    return out;
  }
  const say = (id, html) => { const el = $(id); if (el) el.innerHTML = html; };

  async function load() {
    if (!data) root.innerHTML = '<p class="spin">Loading the benchmark presets...</p>';
    let d;
    try { d = await (await fetch(`/api/benchmarks/page?${new URLSearchParams({ preset })}`)).json(); }
    catch (e) { root.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
    if (d.error) { root.innerHTML = `<p class="err">${esc(d.error)}</p>`; return; }
    data = d;
    preset = d.preset.id;
    const u = new URL(location.href);
    u.searchParams.set("preset", preset);
    history.replaceState(null, "", u);
    const p = d.preset, rules = d.status.rules || {};
    const picker = `<div class="dm-row">${d.presets.map((x) => `<button class="${x.id === preset ? "primary" : ""}" data-preset="${esc(x.id)}"
        title="${esc(x.reference ? `Your ${x.reference}` : "Not one of your references")}">${esc(x.name)}${x.reference && !x.name.toLowerCase().includes(x.reference) ? ` <span class="small">(${esc(x.reference)})</span>` : ""}</button>`).join("")}</div>`;
    const byMap = (d.status.by_map || []).map((m) => `<tr><td>${esc(mapName(m.map))}</td><td class="num">${m.matches}</td>
      <td>${m.thin ? '<span class="pill L">thin</span>' : ""}</td><td class="small muted">${esc((m.newest || "").slice(0, 10))}</td></tr>`).join("");
    root.innerHTML = `${picker}
      <div class="card"><h2>1. The preset: ${esc(p.name)}</h2>
        <p class="muted small">A preset is one set of benchmark demos that your players and team are graded against.
          ${p.your_reference ? `This one is your <b>${esc(p.your_reference)}</b>.` : "It is not one of your references (Settings > Your team picks them)."}
          It counts ${p.matches_counted} of the ${p.matches_tagged} demos tagged for it.</p>
        <dl class="kv"><dt>Newest only</dt><dd>${rules.max_age_days ? `matches of the last ${rules.max_age_days} days` : "any age"}</dd>
          <dt>Per team and map</dt><dd>${rules.max_maps_per_team_per_map ? `at most ${rules.max_maps_per_team_per_map} maps` : "no limit"}</dd>
          <dt>From patch</dt><dd>${esc(rules.patch_cutoff || "any")}</dd></dl>
        ${byMap ? `<table class="t dm-table" style="margin-top:8px"><tr><th>Map</th><th class="num">Demos</th><th></th><th>Newest</th></tr>${byMap}</table>`
          : '<p class="muted">No demos counted yet: the next cards say which to get.</p>'}
        <div class="dm-row" style="margin-top:8px"><label title="Every team in this preset's demos gets full habit and scouting views (The Ops, team habits) from them, without an opponent tag. The demos still count for the benchmark.">
          <input type="checkbox" id="bmscout" ${d.scouting.all ? "checked" : ""}> Scout every team in these demos</label>
          <span class="small muted">${d.scouting.all ? "" : d.scouting.teams.length ? `Scouted now: ${d.scouting.teams.map(esc).join(", ")}` : "Turn it on for your own division: those are the teams you play."}</span>
          <span class="small" id="bmscoutmsg"></span></div>
        <p class="small"><a href="/benchmarks?o=presets">Change its rules or make your own preset</a></p></div>
      <div class="card"><h2>2. Teams: whose demos to collect</h2><div id="bmteams"></div></div>
      <div class="card"><h2>3. Maps: which maps, and how many per team</h2><div id="bmmaps"></div></div>
      <div class="card"><h2>4. Still to download</h2><div id="bmneed"></div></div>
      <div class="card"><h2>5. Inbox folder: where the downloads go</h2><div id="bminbox"></div></div>
      <div class="card"><h2>6. Refresh: check what is counted</h2><div id="bmrefresh"></div></div>`;
    root.querySelectorAll("button[data-preset]").forEach((b) => (b.onclick = () => { preset = b.dataset.preset; data = null; load(); }));
    $("bmscout").onchange = async (e) => {
      try {
        await post("/api/benchmarks/scouting", { preset, all: e.target.checked });
        say("bmscoutmsg", '<span class="won">saved</span>');
      } catch (err) { e.target.checked = !e.target.checked; say("bmscoutmsg", `<span class="err">${esc(err.message)}</span>`); }
    };
    teamsCard(); mapsCard(); needCard(); inboxCard(); refreshCard();
  }

  function teamsCard() {
    const el = $("bmteams"), d = data;
    if (d.preset.faceit_division) {
      el.innerHTML = "";
      teamsView = window.STRATMAX_FACEIT_DIV(el, { preset, embedded: true, onTarget: refreshTargets });
      return;
    }
    teamsView = null;
    el.innerHTML = `<p class="muted small">${esc(d.preset.name)} is not a FACEIT division, so its teams are typed in: one team per line,
        written as it shows in the demos.</p>
      <textarea id="bmteamlist" rows="6" style="width:100%">${esc(d.targets.teams.join("\n"))}</textarea>
      <div class="dm-row"><button id="bmteamsave" class="primary">Save the teams</button><span class="small" id="bmteammsg"></span></div>`;
    $("bmteamsave").onclick = async () => {
      try {
        await post("/api/benchmarks/teams", { preset, teams: $("bmteamlist").value.split("\n") });
        say("bmteammsg", '<span class="won">saved</span>');
        refreshTargets();
      } catch (e) { say("bmteammsg", `<span class="err">${esc(e.message)}</span>`); }
    };
  }

  async function refreshTargets() {
    try {
      data = await (await fetch(`/api/benchmarks/page?${new URLSearchParams({ preset })}`)).json();
      mapsCard(); needCard();
    } catch (e) { /* the cards keep what they show */ }
  }

  function mapsCard() {
    const el = $("bmmaps"), t = data.targets, on = new Set(t.maps);
    el.innerHTML = `<p class="muted small">Pick the maps you want this preset's demos on (your map pool is marked), and how many maps
        of each target team per map. Without maps the target teams do nothing yet.</p>
      <div class="dm-row">${data.maps.map((m) => `<label class="small"><input type="checkbox" data-map="${esc(m.map)}"${on.has(m.map) ? " checked" : ""}>
        ${esc(mapName(m.map))}${m.in_pool ? ' <span class="muted">(pool)</span>' : ""}</label>`).join("")}</div>
      <div class="dm-row"><label class="dm-lab">Maps per team per map <input id="bmper" type="number" min="1" max="50" value="${esc(t.per_team_per_map || 5)}" style="width:80px"></label>
        <button id="bmmapsave" class="primary" style="align-self:flex-end">Save the maps</button><span class="small" id="bmmapmsg" style="align-self:flex-end"></span></div>`;
    $("bmmapsave").onclick = async () => {
      const maps = [...el.querySelectorAll("input[data-map]")].filter((c) => c.checked).map((c) => c.dataset.map);
      try {
        await post("/api/benchmarks/maps", { preset, maps, per_team_per_map: Number($("bmper").value) });
        say("bmmapmsg", '<span class="won">saved</span>');
        refreshTargets();
      } catch (e) { say("bmmapmsg", `<span class="err">${esc(e.message)}</span>`); }
    };
  }

  function needCard() {
    const el = $("bmneed"), t = data.targets, w = data.want;
    if (!t.teams.length || !t.maps.length) {
      el.innerHTML = `<p class="muted">Pick ${!t.teams.length ? "target teams (card 2)" : ""}${!t.teams.length && !t.maps.length ? " and " : ""}${!t.maps.length ? "maps (card 3)" : ""} first:
        this card then lists what is still missing.</p>`;
      return;
    }
    const rows = w.by_team_and_map.filter((r) => r.missing).map((r) => `<tr><td>${esc(r.team)}</td><td>${esc(mapName(r.map))}</td>
      <td class="num">${r.have} of ${r.want}</td>${data.preset.faceit_division ? "" : `<td><a href="${esc(r.find_on_hltv)}" target="_blank" rel="noopener">search HLTV</a></td>`}</tr>`).join("");
    const pasted = w.checklist.map((i) => `<li><a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.url)}</a>${i.map ? ` (${esc(mapName(i.map))})` : ""}</li>`).join("");
    el.innerHTML = `<p class="muted small">${w.missing_maps ? `${w.missing_maps} maps still to download.` : "Nothing missing: every target team has its maps."}
        StratMax never downloads them itself: open the links, download the demos and put them in the folder of card 5.</p>
      ${rows ? `<table class="t dm-table"><tr><th>Team</th><th>Map</th><th class="num">Have</th>${data.preset.faceit_division ? "" : "<th></th>"}</tr>${rows}</table>` : ""}
      ${pasted ? `<h3>Pages you pasted</h3><ul>${pasted}</ul>` : ""}
      ${data.preset.faceit_division && w.missing_maps ? '<h3>Their matches on FACEIT</h3><div id="bmfaceit"><p class="spin small">Asking FACEIT for their matches on these maps...</p></div>' : ""}`;
    if (data.preset.faceit_division && w.missing_maps) faceitDownloads();
  }

  async function faceitDownloads() {
    const box = $("bmfaceit");
    let d;
    try { d = await (await fetch(`/api/benchmarks/download?${new URLSearchParams({ preset })}`)).json(); }
    catch (e) { box.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
    if (!d.configured) { box.innerHTML = `<p class="muted">${esc(d.why)}</p>`; return; }
    if (d.error || !d.season) { box.innerHTML = `<p class="${d.error ? "err" : "muted"}">${esc(d.error || d.why)}</p>`; return; }
    const missing = new Map(data.want.by_team_and_map.filter((r) => r.missing).map((r) => [`${r.team.toLowerCase()}|${r.map}`, r]));
    box.innerHTML = `<p class="muted small">Season ${d.season}, not stored yet, on your target maps, newest first.</p>` + d.teams.map((t) => {
      if (!t.found) return `<p class="small"><b>${esc(t.team)}</b>: <span class="muted">not found in season ${d.season} on FACEIT.</span></p>`;
      const rows = t.matches.map((m) => `<tr><td class="nw">${esc((m.date || "").slice(0, 10))}</td><td>${esc(m.opponent || "-")}</td>
        <td class="small">${m.maps.map((x) => esc(mapName(x.map))).join(", ")}</td>
        <td><a href="${esc(m.match_room)}" target="_blank" rel="noopener">match room</a></td></tr>`).join("");
      const need = [...missing.values()].filter((r) => r.team.toLowerCase() === t.team.toLowerCase()).map((r) => mapName(r.map)).join(", ");
      return `<h4>${esc(t.team)}${need ? ` <span class="muted small">(missing: ${esc(need)})</span>` : ""}</h4>${rows
        ? `<table class="t dm-table"><tr><th>Date</th><th>Against</th><th>Maps</th><th></th></tr>${rows}</table>`
        : '<p class="muted small">No more matches of theirs on these maps this season.</p>'}`;
    }).join("");
  }

  function inboxCard() {
    const el = $("bminbox"), ib = data.inbox;
    if (!ib.folders.length) {
      el.innerHTML = '<p class="muted">No inbox folder is set up yet. <a href="/setup?o=inbox">Set one up</a>.</p>';
      return;
    }
    el.innerHTML = `<p class="muted small">Demos put in this folder are tagged for ${esc(data.preset.name)} when they are imported.
        Its map subfolders (${esc(ib.map_folders.join(", "))}) work too.</p>
      <ul>${ib.folders.map((f) => `<li><code>${esc(f.path)}</code> ${f.exists ? `<span class="muted">(${f.demo_files} demo files waiting)</span>` : '<span class="err">(not found)</span>'}</li>`).join("")}</ul>
      <div class="dm-row"><button id="bmimport" class="primary"${ib.waiting ? "" : " disabled"}>Take new downloads (${ib.waiting})</button>
        <a href="/setup?o=inbox">Inbox folders</a><span class="small" id="bmimportmsg"></span></div>`;
    $("bmimport").onclick = async () => {
      try {
        await post("/api/import/start", { kind: "inbox", paths: [] });
        say("bmimportmsg", 'Importing in the background (20 to 40 seconds per map). <a href="/demos">Progress on Demos</a>; Refresh below once it is done.');
      } catch (e) { say("bmimportmsg", `<span class="err">${esc(e.message)}</span>`); }
    };
  }

  function refreshCard() {
    const el = $("bmrefresh");
    el.innerHTML = `<p class="muted small">Checks what the preset counts under its rules: new demos since the last refresh, demos
        getting too old soon, and stored demos it leaves out (kept on disk, not counted). Nothing is deleted.</p>
      <button id="bmrefreshgo">Refresh ${esc(data.preset.name)}</button><div id="bmrefreshout"></div>`;
    $("bmrefreshgo").onclick = async () => {
      say("bmrefreshout", '<p class="spin small">Checking...</p>');
      try {
        const r = await post("/api/benchmarks/refresh", { preset });
        const p = (r.presets || [])[0] || {};
        say("bmrefreshout", `<dl class="kv"><dt>Counted</dt><dd>${p.counted ?? 0} demos</dd>
          <dt>New since last refresh</dt><dd>${(p.new_since_last_refresh || []).length}</dd>
          <dt>Getting old soon</dt><dd>${(p.ageing_out_soon || []).length}</dd>
          <dt>Left out</dt><dd>${(p.archived || []).length}${(p.archived || []).length ? ` <span class="muted small">(${esc([...new Set(p.archived.map((a) => a.why))].join("; "))})</span>` : ""}</dd>
          <dt>Maps still to download</dt><dd>${p.missing_maps ?? 0}</dd>
          ${r.needs_reingest && r.needs_reingest.length ? `<dt>To rebuild</dt><dd>${r.needs_reingest.length} matches (Settings > Checks & glossary)</dd>` : ""}</dl>`);
        refreshTargets();
      } catch (e) { say("bmrefreshout", `<p class="err">${esc(e.message)}</p>`); }
    };
  }

  window.STRATMAX_CARDS = { ...(window.STRATMAX_CARDS || {}), benchmarks: (el) => { root = el; data = null; load(); } };
})();
