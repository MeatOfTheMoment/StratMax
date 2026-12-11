// The Demos page's own cards (D-127): Import (Explorer: files or a folder, added in the background), the inbox, and
// the stored matches with their match type and tags as dropdowns. section.js puts them above the option list.
"use strict";
(() => {
  const TOKEN = document.querySelector('meta[name="stratmax-token"]').content;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const TYPE_WORDS = { unknown: "not set" };
  let root = null, shown = 25, lastAdded = new Set(), polling = null, wasRunning = false;
  let sortBy = "played", sortDesc = true, fType = "", fTag = "";  // Stored matches: newest first until a column header is clicked
  const $ = (id) => document.getElementById(id);

  async function get(url) {
    const r = await fetch(url);
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    return body;
  }
  async function post(url, data) {
    const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": TOKEN }, body: JSON.stringify(data) });
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    return body;
  }

  // --- Import -------------------------------------------------------------------------------------------------------
  function importCard() {
    return `<div class="card"><h2>Import demos</h2>
      <p class="muted small">Pick demo files (.dem), compressed demos or archives (.zip, .rar, .7z), several at once, or a
        whole folder (its subfolders too). StratMax keeps its own compressed copy of each demo and then removes your file, to save room (a file that could not be read stays).</p>
      <div class="dm-row"><label class="dm-lab">Match type
        <select id="imtype"><option value="">not set yet</option><option>official</option><option>scrim</option><option>pug</option><option>practice</option><option>trial</option></select></label></div>
      <div class="dm-row"><button id="imfiles" class="primary">Import files...</button> <button id="imfolder">Import a folder...</button></div>
      <p class="muted small" id="impickmsg"></p>
      <details class="small"><summary class="muted">or type a path</summary>
        <div class="dm-row"><input id="impath" placeholder="C:\\Users\\you\\Downloads\\demo.dem" style="flex:1;min-width:200px"> <button id="impathgo">Import</button></div></details>
      <div id="improgress"></div></div>`;
  }

  async function startImport(kind, paths) {
    $("impickmsg").textContent = "";
    try {
      const st = await post("/api/import/start", { kind, paths, match_type: $("imtype") ? $("imtype").value : "" });
      showProgress(st);
      watch();
    } catch (e) { $("impickmsg").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
  }

  async function pick(kind) {
    $("impickmsg").textContent = "A Windows window is open to pick from (if you don't see it, it may be behind the browser).";
    $("imfiles").disabled = $("imfolder").disabled = true;
    try {
      const r = await post("/api/import/pick", { kind });
      if (!r.paths.length) { $("impickmsg").textContent = "Nothing picked."; return; }
      await startImport("paths", r.paths);
    } catch (e) { $("impickmsg").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
    finally { $("imfiles").disabled = $("imfolder").disabled = false; }
  }

  function rowsTable(rows) {
    if (!rows || !rows.length) return "";
    return `<table class="t"><tr><th>File</th><th>Result</th><th>Match</th></tr>${rows.map((r) => `<tr>
      <td>${esc(r.file)}</td><td class="${r.result === "failed" ? "err" : r.result.startsWith("added") ? "won" : ""}">${esc(r.result)}${r.why ? `<div class="muted small">${esc(r.why)}</div>` : ""}${r.original ? `<div class="muted small">${esc(r.original)}</div>` : ""}</td>
      <td>${r.match_id ? `<a href="/replay?match=${encodeURIComponent(r.match_id)}">${esc(r.match_id.slice(0, 12))}</a>` : ""}</td></tr>`).join("")}</table>`;
  }

  function showProgress(st) {
    const box = $("improgress");
    if (!box || !st || !st.kind) return;
    const what = st.kind === "inbox" ? " from the inbox" : "";
    if (st.running) {
      const n = st.total == null ? "" : `${st.done} of ${st.total} file${st.total === 1 ? "" : "s"} done`;
      box.innerHTML = `<div class="spin box"><div>Adding demos${what}${n ? `: ${esc(n)}` : "..."}
        ${st.current ? `<div class="muted">Now: ${esc(st.current)}${/\.(dem|zst|gz|bz2|xz|zip|rar|7z)$/i.test(st.current) ? " (20 to 40 seconds per map)" : ""}</div>` : ""}
        <div class="muted">You can leave this page or use the rest of StratMax: the import keeps going, and StratMax stays
          open until it is done. Come back to Demos to see the result.</div></div></div>${rowsTable(st.rows)}`;
      return;
    }
    const next = (st.next || []).map((x) => `<li>${esc(x)}</li>`).join("");
    const waiting = st.waiting && st.waiting.length ? `<li>Still downloading, so left for later: ${esc(st.waiting.join(", "))}</li>` : "";
    box.innerHTML = `<div class="dm-done"><strong>Import${what} finished${st.finished ? ` at ${esc(st.finished)}` : ""}.</strong>
      ${st.problem ? `<p class="err">${esc(st.problem)}</p>` : ""}<ul class="dm-next">${next}${waiting}</ul></div>${rowsTable(st.rows)}`;
  }

  function watch() {
    if (polling) return;
    polling = setInterval(async () => {
      let st;
      try { st = await get("/api/import/status"); } catch { return; }
      showProgress(st);
      lockButtons(st.running);
      if (!st.running) {
        clearInterval(polling); polling = null;
        lastAdded = new Set((st.rows || []).filter((r) => r.match_id && r.result.startsWith("added")).map((r) => r.match_id));
        loadInbox(); loadStored(); loadMissing(false);
      }
    }, 2000);
  }

  function lockButtons(running) {
    for (const id of ["imfiles", "imfolder", "impathgo", "inboxgo"]) if ($(id)) $(id).disabled = !!running;
    wasRunning = !!running;
  }

  // --- Inbox --------------------------------------------------------------------------------------------------------
  function inboxCard() {
    return `<div class="card"><h2>Inbox</h2><div id="inboxbox"><p class="spin small">Looking in the inbox folder...</p></div>
      <p class="muted small"><a href="/setup?o=inbox">Inbox folders</a> &middot; <a href="/setup?o=watch">Keep watching while StratMax is open</a></p></div>`;
  }

  async function loadInbox() {
    const box = $("inboxbox");
    if (!box) return;
    try {
      const d = await get("/api/demos/inbox");
      const folders = d.folders.map((f) => `<code>${esc(f)}</code>`).join(", ") || "none set";
      box.innerHTML = d.count
        ? `<div class="big">${d.count}</div><p>new demo file${d.count === 1 ? "" : "s"} waiting in ${folders}.</p>
           <details class="small"><summary class="muted">which files</summary><p class="muted">${esc(d.waiting.join(", "))}</p></details>
           <p class="muted small">They get the match type <b>${esc(TYPE_WORDS[d.match_type] || d.match_type)}</b>${d.benchmark_files ? `; ${d.benchmark_files} in benchmark folders are tagged for their preset` : ""}.</p>
           <button id="inboxgo" class="primary"${wasRunning ? " disabled" : ""}>Import now</button>`
        : `<p class="muted">Nothing new in ${folders}.</p>${d.missing_folders.length ? `<p class="err small">Not found: ${esc(d.missing_folders.join(", "))}</p>` : ""}`;
      if ($("inboxgo")) $("inboxgo").onclick = () => startImport("inbox", []);
    } catch (e) { box.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
  }

  // --- Stored matches -----------------------------------------------------------------------------------------------
  function storedCard() {
    return `<div class="card"><h2>Stored matches</h2>
      <p class="muted small">Newest first; click a column name to sort by it. Change a match type or a tag here and it
        is saved at once.</p>
      <div class="dm-row" id="storedfilters"></div>
      <p class="small" id="storedmsg"></p>
      <div id="storedbox"><p class="spin small">Loading...</p></div>
      <p class="muted small" id="cs2line"></p></div>`;
  }

  async function loadStored() {
    const box = $("storedbox");
    if (!box) return;
    let d;
    const q = new URLSearchParams({ limit: shown, sort: sortBy, desc: sortDesc ? 1 : 0, type: fType, tag: fTag });
    try { d = await get(`/api/demos/stored?${q}`); } catch (e) { box.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
    showFilters(d);
    if (!d.all_total) { box.innerHTML = '<p class="muted">No demos stored yet: import some above.</p>'; return; }
    if (!d.items.length) { box.innerHTML = '<p class="muted">No stored match fits these filters.</p>'; return; }
    const typeSel = (m) => `<select data-type="${esc(m.match_id)}" title="Match type">${d.match_types.map((t) =>
      `<option value="${esc(t)}"${(m.match_type || "unknown") === t ? " selected" : ""}>${esc(TYPE_WORDS[t] || t)}</option>`).join("")}</select>`;
    const tagSel = (m) => {
      const have = new Set(m.scopes);
      const add = d.add_tags.filter((t) => !have.has(t.tag));
      return `<select data-tag="${esc(m.match_id)}" title="Tags: pick one to add or remove it"><option value="">${esc(m.tags.map((t) => t.label).join(", ") || "no tags")}</option>
        ${add.length ? `<optgroup label="Add">${add.map((t) => `<option value="+${esc(t.tag)}">${esc(t.label)}</option>`).join("")}</optgroup>` : ""}
        ${m.tags.length ? `<optgroup label="Remove">${m.tags.map((t) => `<option value="-${esc(t.tag)}">${esc(t.label)}</option>`).join("")}</optgroup>` : ""}</select>`;
    };
    const rows = d.items.map((m) => `<tr${lastAdded.has(m.match_id) ? ' class="dm-new"' : ""}>
      <td class="nw" title="${esc(m.played_at || "")}">${esc((m.played_at || "").slice(0, 10))}${lastAdded.has(m.match_id) ? ' <span class="pill W">new</span>' : ""}</td>
      <td class="nw">${esc((m.map || "").replace("de_", ""))}</td>
      <td><a href="/replay?match=${encodeURIComponent(m.match_id)}">${esc(m.team_a)} vs ${esc(m.team_b)}</a></td>
      <td class="num nw">${esc(m.score_a)}-${esc(m.score_b)}</td>
      <td>${typeSel(m)}</td>
      <td>${tagSel(m)}</td>
      <td class="dm-acts"><button class="dm-cs2" data-cs2="${esc(m.match_id)}" title="Watch in CS2: writes a playable copy into CS2's folder and gives the console command">CS2</button>
        <button class="dm-cs2 dm-del" data-del="${esc(m.match_id)}" data-label="${esc(`${(m.map || "").replace("de_", "")} ${m.team_a} ${m.score_a}-${m.score_b} ${m.team_b}, ${(m.played_at || "").slice(0, 10)}`)}" title="Delete this match from StratMax (for a file added by mistake)">Delete</button></td>
      <td class="small" data-msg="${esc(m.match_id)}"></td></tr>`).join("");
    const th = (key, label) => `<th><button class="dm-sort${sortBy === key ? " on" : ""}" data-sort="${key}" title="Sort by ${esc(label.toLowerCase())}">${esc(label)}${sortBy === key ? (sortDesc ? " &#9660;" : " &#9650;") : ""}</button></th>`;
    box.innerHTML = `<table class="t dm-table"><tr>${th("played", "Played")}${th("map", "Map")}${th("teams", "Teams")}${th("score", "Score")}${th("type", "Match type")}${th("tags", "Tags")}<th></th><th></th></tr>${rows}</table>
      <p class="muted small">${d.items.length} of ${d.total} shown${d.total !== d.all_total ? ` (${d.all_total} stored in all)` : ""}.
        ${d.total > d.items.length ? '<button id="storedmore">Show 25 more</button>' : ""}
        <a href="/demos?o=list">Search all stored matches</a></p>`;
    if ($("storedmore")) $("storedmore").onclick = () => { shown += 25; loadStored(); };
    box.querySelectorAll("button[data-sort]").forEach((b) => (b.onclick = () => {
      const k = b.dataset.sort;
      if (k === sortBy) sortDesc = !sortDesc;
      else { sortBy = k; sortDesc = k === "played" || k === "score"; }
      loadStored();
    }));
    const msg = (id, html) => { const el = box.querySelector(`[data-msg="${CSS.escape(id)}"]`); if (el) el.innerHTML = html; };
    box.querySelectorAll("button[data-cs2]").forEach((b) => (b.onclick = async () => {
      const id = b.dataset.cs2;
      b.disabled = true;
      msg(id, '<span class="muted">writing a playable copy for CS2 (a few seconds)...</span>');
      try {
        const res = await post("/api/demos/cs2/watch", { match: id });
        msg(id, `In CS2's console (~): <code class="dm-cmd">${esc(res.command)}</code> <button data-copy="${esc(res.command)}">Copy</button>` +
          (res.moments ? `<div class="muted">then <code>exec stratmax</code> lists ${res.moments} flagged moments (sm1, sm2, ...)</div>` : ""));
        const c = box.querySelector(`[data-msg="${CSS.escape(id)}"] button[data-copy]`);
        if (c) c.onclick = () => navigator.clipboard.writeText(c.dataset.copy).then(() => (c.textContent = "Copied"));
        loadCs2();
      } catch (e) { msg(id, `<span class="err">${esc(e.message)}</span>`); }
      finally { b.disabled = false; }
    }));
    box.querySelectorAll("button[data-del]").forEach((b) => (b.onclick = async () => {
      const id = b.dataset.del;
      if (!confirm(`Delete ${b.dataset.label} from StratMax?\n\nThis removes StratMax's stored copy of the demo and everything ` +
        "read from it: its rounds and stats, match type and tags, drawings, playlist entries and its copy for CS2. " +
        "It cannot be undone; importing the demo file again brings the match back.")) return;
      b.disabled = true;
      msg(id, '<span class="muted">deleting...</span>');
      try {
        const res = await post("/api/demos/delete", { match: id });
        lastAdded.delete(id);
        await loadStored();
        const note = $("storedmsg");
        if (note) note.innerHTML = `<span class="won">Deleted ${esc(res.match)}.</span>`;
        loadCs2();
        loadMissing(false);
      } catch (e) { b.disabled = false; msg(id, `<span class="err">${esc(e.message)}</span>`); }
    }));
    box.querySelectorAll("select[data-type]").forEach((s) => (s.onchange = async () => {
      const id = s.dataset.type;
      msg(id, '<span class="muted">saving...</span>');
      try { await post("/api/demos/type", { match: id, match_type: s.value }); msg(id, '<span class="won">saved</span>'); }
      catch (e) { msg(id, `<span class="err">${esc(e.message)}</span>`); }
    }));
    box.querySelectorAll("select[data-tag]").forEach((s) => (s.onchange = async () => {
      const id = s.dataset.tag, v = s.value;
      if (!v) return;
      msg(id, '<span class="muted">saving...</span>');
      try {
        await post("/api/demos/tag", { match: id, tag: v.slice(1), remove: v[0] === "-" });
        await loadStored();
        msg(id, '<span class="won">saved</span>');
      } catch (e) { s.value = ""; msg(id, `<span class="err">${esc(e.message)}</span>`); }
    }));
  }

  function showFilters(d) {
    const el = $("storedfilters");
    if (!el) return;
    el.innerHTML = `<label class="dm-lab">Match type <select id="ftype"><option value="">all types</option>${d.match_types.map((t) =>
        `<option value="${esc(t)}"${fType === t ? " selected" : ""}>${esc(TYPE_WORDS[t] || t)}</option>`).join("")}</select></label>
      <label class="dm-lab">Tag <select id="ftag"><option value="">any tag</option>${d.tag_filters.map((t) =>
        `<option value="${esc(t.tag)}"${fTag === t.tag ? " selected" : ""}>${esc(t.label)}</option>`).join("")}</select></label>
      ${fType || fTag ? '<button id="fclear" style="align-self:flex-end">Show all</button>' : ""}`;
    $("ftype").onchange = () => { fType = $("ftype").value; shown = 25; loadStored(); };
    $("ftag").onchange = () => { fTag = $("ftag").value; shown = 25; loadStored(); };
    if ($("fclear")) $("fclear").onclick = () => { fType = fTag = ""; shown = 25; loadStored(); };
  }

  async function loadCs2() {
    const el = $("cs2line");
    if (!el) return;
    try {
      const c = await get("/api/demos/cs2");
      if (!c.found) { el.textContent = `CS2's folder was not found (${c.why}); set cs2.demo_folder in config\\settings.yaml.`; return; }
      el.innerHTML = c.count
        ? `Playable copies for CS2: ${c.count} (${(c.bytes / 1e9).toFixed(1)} GB), extra to StratMax's own.
           <a href="/setup?o=storage">Purge them in Settings &gt; Storage</a>`
        : "The CS2 button writes a playable copy into CS2's folder (CS2 cannot open StratMax's compressed copy).";
    } catch { el.textContent = ""; }
  }

  // --- Missing demos (from FACEIT, D-125) ------------------------------------------------------------------------------
  function missingCard() {
    return `<div class="card dm-missing"><h2>Missing demos</h2>
      <p class="muted small">Your FACEIT league matches of the last year without a stored demo. Open a match room,
        download its demo there, then import it here: after an import StratMax links new demos to FACEIT, so they drop
        off this list by themselves.</p>
      <div id="missingbox"><p class="spin small">Linking your stored demos to FACEIT and asking for your league matches (the first look takes 10 to 20 seconds)...</p></div></div>`;
  }

  async function loadMissing(refresh) {
    const box = $("missingbox");
    if (!box) return;
    if (refresh) box.innerHTML = '<p class="spin small">Linking stored demos and asking FACEIT again...</p>';
    let d;
    try { d = await get(`/api/demos/missing${refresh ? "?refresh=1" : ""}`); } catch (e) { box.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
    if (!d.configured) { box.innerHTML = `<p class="muted">${esc(d.why)}. <a href="/connections">Connections</a></p>`; return; }
    if (d.error) { box.innerHTML = `<p class="err">${esc(d.error)}</p><button id="missingagain">Try again</button>`; $("missingagain").onclick = () => loadMissing(true); return; }
    const c = d.counts || {}, rows = d.matches || [];
    const age = (d.notes || []).find((n) => n.startsWith("FACEIT data kept"));
    const lk = d.linking || {};
    const linkNote = lk.linked_now ? `Just linked ${lk.linked_now} stored demo${lk.linked_now === 1 ? "" : "s"} to FACEIT. `
      : "";
    const unlinked = lk.still_unlinked ?? lk.unlinked_before ?? 0;
    box.innerHTML = `<div class="dm-row"><span><span class="big">${c.missing || 0}</span> missing${c["partly stored"] ? `, ${c["partly stored"]} partly stored (a Bo3 with maps missing)` : ""}
        <span class="muted small">&middot; ${c.stored || 0} stored</span></span>
        <button id="missingrefresh" style="margin-left:auto">Refresh</button></div>
      <p class="muted small">${esc(linkNote)}${unlinked ? `${unlinked} of your stored matches are not FACEIT league matches (or could not be matched: a demo is matched by 8 shared players and the map).` : ""}
        ${lk.problem ? `<span class="err">FACEIT: ${esc(lk.problem)}</span>` : ""}</p>
      ${rows.length ? `<table class="t dm-table"><tr><th>Date</th><th>Against</th><th>League</th><th>Result</th><th></th></tr>${rows.map((m) => `<tr>
        <td class="nw">${esc((m.date || "").slice(0, 10))}</td><td>${esc(m.against)}</td><td class="small">${esc(m.league)}</td>
        <td class="${m.result === "win" ? "won" : m.result === "loss" ? "lost" : ""}">${esc(m.score || m.result || "")}${m.demo === "partly stored" ? ' <span class="muted small">partly stored</span>' : ""}</td>
        <td class="nw">${m.match_room ? `<a href="${esc(m.match_room)}" target="_blank" rel="noopener">Match room</a>` : ""}</td></tr>`).join("")}</table>`
        : '<p class="muted">Every league match of the last year has its demo stored.</p>'}
      ${(d.problems || []).length ? `<p class="err small">${esc(d.problems.join("; "))}</p>` : ""}
      <p class="muted small">${age ? esc(age) : ""}</p>`;
    $("missingrefresh").onclick = () => loadMissing(true);
  }

  // --- mount ---------------------------------------------------------------------------------------------------------
  async function mount(el) {
    root = el;
    root.innerHTML = `<div class="cards">${importCard()}${inboxCard()}</div>
      <div class="dm-two">${storedCard()}${missingCard()}</div>`;
    $("imfiles").onclick = () => pick("files");
    $("imfolder").onclick = () => pick("folder");
    $("impathgo").onclick = () => {
      const p = $("impath").value.trim();
      if (p) startImport("paths", [p]);
    };
    let st = null;
    try { st = await get("/api/import/status"); } catch { /* shown when an import starts */ }
    if (st && st.kind) {
      showProgress(st);
      lockButtons(st.running);
      if (st.running) watch();
      else lastAdded = new Set((st.rows || []).filter((r) => r.match_id && r.result.startsWith("added")).map((r) => r.match_id));
    }
    loadInbox();
    loadStored();
    loadCs2();
    loadMissing(false);
  }

  window.STRATMAX_CARDS = { ...(window.STRATMAX_CARDS || {}), demos: mount };
})();
