// Settings > Storage (D-128): the room StratMax uses, and the playable copies it wrote into CS2's folder, to purge by
// match type or tag, or one by one. StratMax's own stored demos are never deleted here.
"use strict";
(() => {
  const TOKEN = document.querySelector('meta[name="stratmax-token"]').content;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const gb = (b) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`);
  const TYPE_WORDS = { unknown: "not set" };
  let root = null, fType = "", fTag = "";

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

  const fits = (c) => (!fType || c.match_type === fType) &&
    (!fTag || (fTag === "none" ? !c.scopes.length : fTag === "benchmark" ? c.scopes.some((t) => t.startsWith("benchmark")) : c.scopes.includes(fTag)));

  async function load(msg) {
    root.innerHTML = '<p class="spin">Adding up the room StratMax uses...</p>';
    let d;
    try { d = await get("/api/storage"); } catch (e) { root.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
    const cs2 = d.cs2 || {}, copies = d.copies || [];
    const cs2Total = copies.reduce((a, c) => a + c.bytes, 0);
    const tags = [...new Set(copies.flatMap((c) => c.scopes))].sort();
    const shown = copies.filter(fits), shownBytes = shown.reduce((a, c) => a + c.bytes, 0);
    const quick = (label, type, tag) => `<button data-qt="${esc(type)}" data-qg="${esc(tag)}">${esc(label)}</button>`;
    root.innerHTML = `<div class="cards">
      <div class="card"><h2>StratMax's demos</h2><div class="big">${gb(d.stored_demos.bytes)}</div>
        <p class="muted small">${d.stored_demos.files} stored demos, compressed, in <code>${esc(d.stored_demos.folder)}</code>, plus
          ${gb(d.tables_bytes)} of tables read from them. These are StratMax's only copies: they are not deleted here.</p></div>
      <div class="card"><h2>Copies for CS2</h2><div class="big">${gb(cs2Total)}</div>
        <p class="muted small">${cs2.found ? `${copies.length} playable copies in <code>${esc(cs2.folder)}</code>, written by Watch in CS2. They are extra copies:
          deleting them frees the room, and Watch in CS2 can write any of them again.` : `CS2's folder was not found (${esc(cs2.why)}).`}</p></div>
    </div>
    ${cs2.found ? `<div class="card"><h2>Purge copies for CS2</h2>
      ${msg ? `<p class="won">${esc(msg)}</p>` : ""}
      <div class="dm-row">${quick("Official matches", "official", "")}${quick("Benchmarks", "", "benchmark")}${quick("Scrims", "scrim", "")}${quick("My team", "", "my_team")}${quick("Everything", "", "")}</div>
      <div class="dm-row">
        <label class="dm-lab">Match type <select id="sttype"><option value="">all types</option>${d.match_types.map((t) => `<option value="${esc(t)}"${fType === t ? " selected" : ""}>${esc(TYPE_WORDS[t] || t)}</option>`).join("")}</select></label>
        <label class="dm-lab">Tag <select id="sttag"><option value="">any tag</option><option value="none"${fTag === "none" ? " selected" : ""}>no tags</option>
          <option value="benchmark"${fTag === "benchmark" ? " selected" : ""}>any benchmark</option>${tags.map((t) => `<option value="${esc(t)}"${fTag === t ? " selected" : ""}>${esc(t.replace("_", " ").replace(":", ": "))}</option>`).join("")}</select></label>
        <button id="stpurge" class="primary" style="align-self:flex-end"${shown.length ? "" : " disabled"}>Delete these ${shown.length} (${gb(shownBytes)})</button>
      </div>
      ${shown.length ? `<table class="t dm-table"><tr><th>Played</th><th>Map</th><th>Match</th><th>Type</th><th>Tags</th><th>Size</th><th></th></tr>${shown.map((c) => `<tr>
        <td class="nw">${esc((c.played_at || "").slice(0, 10))}</td><td class="nw">${esc((c.map || "").replace("de_", ""))}</td>
        <td>${c.known ? esc(c.teams) : `<span class="muted">${esc(c.match_id)} (no longer stored)</span>`}</td>
        <td>${esc(c.match_type ? TYPE_WORDS[c.match_type] || c.match_type : "")}</td><td class="small">${esc(c.tags.join(", "))}</td>
        <td class="num nw">${gb(c.bytes)}</td><td><button data-del="${esc(c.match_id)}">Delete</button></td></tr>`).join("")}</table>`
        : '<p class="muted">No copies for CS2 fit these filters.</p>'}</div>` : ""}`;
    if (!cs2.found) return;
    const refilter = () => load();
    $("sttype").onchange = () => { fType = $("sttype").value; refilter(); };
    $("sttag").onchange = () => { fTag = $("sttag").value; refilter(); };
    root.querySelectorAll("button[data-qt]").forEach((b) => (b.onclick = () => { fType = b.dataset.qt; fTag = b.dataset.qg; refilter(); }));
    const del = async (ids, what) => {
      if (!confirm(`Delete ${what} from CS2's folder? StratMax keeps its own stored demos, and Watch in CS2 can write them again.`)) return;
      try {
        const r = await post("/api/storage/cs2/delete", { match_ids: ids });
        load(`Deleted ${r.deleted} cop${r.deleted === 1 ? "y" : "ies"}, ${gb(r.bytes)} freed.`);
      } catch (e) { alert(e.message); }
    };
    $("stpurge").onclick = () => del(shown.map((c) => c.match_id), `these ${shown.length} copies (${gb(shownBytes)})`);
    root.querySelectorAll("button[data-del]").forEach((b) => (b.onclick = () => del([b.dataset.del], "this copy")));
  }
  const $ = (id) => document.getElementById(id);

  window.STRATMAX_CARDS = { ...(window.STRATMAX_CARDS || {}), storage: (el) => { root = el; load(); } };
})();
