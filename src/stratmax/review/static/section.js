// A category page of the StratMax app (Phase 12b, D-111): the console menu's options as screens. Each screen is a
// StratMax tool (the same one Claude uses): its form comes from the tool's own arguments, its answer is shown as
// tables. Tools that change stored data ask first.
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const TOKEN = document.querySelector('meta[name="stratmax-token"]').content;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const words = (s) => String(s ?? "").replace(/^@/, "").replaceAll("_", " ");
  const params = new URLSearchParams(location.search);
  const SECRET = new Set(["key"]);  // never in the address bar or a dialog
  const secId = location.pathname.slice(1);
  let section = null, option = null, tool = null;

  async function callTool(name, args) {
    const r = await fetch(`/api/tool/${encodeURIComponent(name)}`, {
      method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": TOKEN }, body: JSON.stringify(args),
    });
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    return body.result;
  }

  // --- suggestions for players, matches, maps ------------------------------------------------------------------------
  const loaded = {};
  async function suggest(kind) {
    if (loaded[kind]) return;
    loaded[kind] = true;
    try {
      if (kind === "player" || kind === "team") {
        const r = await callTool("list_players", { limit: 300, scope: "all" });
        const names = (r.players || r.items || []).map((p) => p.name).filter(Boolean);
        $("dl-player").innerHTML = ["my team", ...names].map((n) => `<option value="${esc(n)}">`).join("");
        $("dl-team").innerHTML = '<option value="my team">';
      } else if (kind === "match") {
        const r = await callTool("list_demos", { limit: 200, scope: "all" });
        $("dl-match").innerHTML = (r.items || []).map((m) => `<option value="${esc(m.match_id)}">${esc(m.map)} ${esc(m.team_a)} ${m.score_a}-${m.score_b} ${esc(m.team_b)} (${esc((m.played_at || "").slice(0, 10))})</option>`).join("");
      } else if (kind === "map") {
        const r = await (await fetch("/api/views/options")).json();
        $("dl-map").innerHTML = (r.maps || []).map((m) => `<option value="${esc(m.map.replace("de_", ""))}">`).join("");
      }
    } catch { /* suggestions are a convenience */ }
  }
  const listFor = (name) => {
    if (/^(player|player_a|player_b|player_or_team|replacing)$/.test(name)) return "player";
    if (/^(team|opponent)$/.test(name)) return "team";
    if (name === "match") return "match";
    if (name === "map") return "map";
    return null;
  };

  // --- forms from the tool's argument schema --------------------------------------------------------------------------
  function propType(p) {
    const alts = p.anyOf ? p.anyOf.filter((a) => a.type !== "null") : [p];
    const a = alts[0] || {};
    return { type: a.type || "string", enum: a.enum || (a.items && a.items.enum ? null : null), items: a.items, min: a.minimum, max: a.maximum, nullable: !!p.anyOf };
  }

  function field(name, p, required) {
    const t = propType(p), label = `${esc(words(name))}${required ? ' <span class="req">*</span>' : ""}`;
    const title = esc(p.description || "");
    const val = params.get(name) ?? (p.default ?? "");
    if (t.enum) {
      return `<label title="${title}">${label}<select name="${esc(name)}">${required ? "" : '<option value="">-</option>'}` +
        t.enum.map((e) => `<option${String(val) === String(e) ? " selected" : ""}>${esc(e)}</option>`).join("") + "</select></label>";
    }
    if (t.type === "boolean") {
      return `<label class="check" title="${title}"><input type="checkbox" name="${esc(name)}"${val === true || val === "true" ? " checked" : ""}> ${label}</label>`;
    }
    if (t.type === "integer" || t.type === "number") {
      return `<label title="${title}">${label}<input type="number" name="${esc(name)}" data-num="1" step="${t.type === "integer" ? 1 : "any"}"` +
        `${t.min != null ? ` min="${t.min}"` : ""}${t.max != null ? ` max="${t.max}"` : ""} value="${esc(val)}"></label>`;
    }
    if (t.type === "array") {
      const opts = t.items && t.items.enum;
      if (opts) {
        return `<fieldset title="${title}" style="border:0;padding:0;margin:0"><legend class="muted small">${label}</legend>` +
          opts.map((o) => `<label class="check"><input type="checkbox" name="${esc(name)}" value="${esc(o)}" data-arr="1"> ${esc(words(o))}</label>`).join("") + "</fieldset>";
      }
      return `<label title="${title}">${label} <span class="muted">(comma-separated)</span><input name="${esc(name)}" data-list="1" value="${esc(val)}"></label>`;
    }
    const dl = listFor(name);
    if (dl) suggest(dl);
    const type = /date/.test(name) ? "date" : name === "key" ? "password" : "text";
    const big = name === "text" || name === "note" || name === "reason" || name === "players";
    if (big) return `<label title="${title}" style="max-width:520px;min-width:320px">${label}<textarea name="${esc(name)}" rows="3">${esc(val)}</textarea></label>`;
    return `<label title="${title}">${label}<input type="${type}" name="${esc(name)}" value="${type === "password" ? "" : esc(val)}"${type === "password" ? ' autocomplete="off"' : ""}${dl ? ` list="dl-${dl}"` : ""}></label>`;
  }

  function readForm(form, t) {
    const args = { ...(option.fixed || {}) };
    const props = t.schema.properties || {};
    for (const name of Object.keys(props)) {
      if (name in (option.fixed || {})) continue;
      const els = form.querySelectorAll(`[name="${CSS.escape(name)}"]`);
      if (!els.length) continue;
      const el = els[0];
      if (el.dataset.arr) { const v = [...els].filter((e) => e.checked).map((e) => e.value); if (v.length) args[name] = v; continue; }
      if (el.type === "checkbox") { if (el.checked) args[name] = true; continue; }
      const v = el.value.trim();
      if (v === "") continue;
      if (el.dataset.num) args[name] = Number(v);
      else if (el.dataset.list) args[name] = v.split(",").map((x) => x.trim()).filter(Boolean);
      else args[name] = v;
    }
    return args;
  }

  // --- results as tables ----------------------------------------------------------------------------------------------
  const isMetric = (v) => v && typeof v === "object" && !Array.isArray(v) && "value" in v && ("n" in v || "confidence" in v);
  function inline(v, key) {
    if (v == null) return '<span class="muted">-</span>';
    if (isMetric(v)) return `${inline(v.value)}${v.n != null ? ` <span class="conf">n ${esc(v.n)}</span>` : ""}${v.confidence ? ` <span class="conf ${esc(v.confidence)}">${esc(v.confidence)}</span>` : ""}`;
    if (typeof v === "boolean") return v ? "yes" : "no";
    if (typeof v === "number") return esc(Number.isInteger(v) ? v : Math.round(v * 1000) / 1000);
    if (typeof v === "string") {
      if (/^https?:\/\//.test(v)) return `<a href="${esc(v)}" target="_blank" rel="noopener">${esc(v.length > 60 ? v.slice(0, 57) + "..." : v)}</a>`;
      if (key && /match_id$|^match$/.test(key) && /^m_[0-9a-f]{6,}/.test(v)) return `<a href="/replay?match=${encodeURIComponent(v)}">${esc(v)}</a>`;
      if (key === "confidence") return `<span class="conf ${esc(v)}">${esc(v)}</span>`;
      return esc(v);
    }
    if (Array.isArray(v)) {
      if (v.every((x) => x == null || typeof x !== "object")) return esc(v.map((x) => (x == null ? "-" : x)).join(", "));
      return `<details><summary>${v.length} items</summary>${block(v, key, 9)}</details>`;
    }
    const keys = Object.keys(v);
    if (keys.length <= 4 && keys.every((k) => v[k] == null || typeof v[k] !== "object")) {
      return keys.map((k) => `<span class="muted">${esc(words(k))}</span> ${inline(v[k], k)}`).join(", ");
    }
    return `<details><summary>${keys.length} values</summary>${block(v, key, 9)}</details>`;
  }

  function table(rows, depth) {
    const cols = [];
    for (const r of rows.slice(0, 200)) for (const k of Object.keys(r)) if (!cols.includes(k)) cols.push(k);
    const shown = cols.slice(0, 14);
    const head = `<tr>${shown.map((c) => `<th>${esc(words(c))}</th>`).join("")}</tr>`;
    const body = (list) => list.map((r) => `<tr>${shown.map((c) => {
      const v = r[c];
      return `<td${typeof v === "number" ? ' class="num"' : ""}>${inline(v, c)}</td>`;
    }).join("")}</tr>`).join("");
    const first = rows.slice(0, 60);
    const html = `<table class="t">${head}${body(first)}</table>` +
      (rows.length > 60 ? `<details><summary>${rows.length - 60} more rows</summary><table class="t">${head}${body(rows.slice(60))}</table></details>` : "") +
      (cols.length > shown.length ? `<p class="muted small">Also in each row: ${esc(cols.slice(14).map(words).join(", "))} (see Raw answer).</p>` : "");
    const chart = barChart(rows, cols);
    return chart ? `${chart}<details class="astable"><summary>Show as table</summary>${html}</details>` : html;
  }

  // --- a table's numbers as bars (D-153) ------------------------------------------------------------------------------
  // A table of a few named rows with numbers (areas, buy types, maps, players, situations) is drawn as horizontal
  // bars, one number at a time (buttons pick which); the table stays under "Show as table". Lists you act on (matches,
  // roster, notes, the watchlist) stay tables.
  const NO_CHART = new Set(["list_demos", "list_players", "get_roster", "list_prospects", "@notes_list", "list_my_matches",
    "get_want_list", "@presets_overview", "get_preset_status", "get_glossary", "list_zones", "list_playlists", "get_playlist",
    "get_round_timeline", "get_round_snapshot", "@inbox_folders", "@faceit_missing", "get_mistake_log", "@setup_check",
    "@connections", "@faceit_status", "@watch_status", "list_plays", "@team_settings", "@claude_connection", "@money_recheck"]);
  const SKIP_COL = /(^n$|_n$|^id$|_id$|steamid|^rank$|^year$|season|^round$|^round_|^tick|_tick$|date|^played)/;
  const PREFER = /(win|pct|percent|rate|rating|adr|kast|kd|grade|score|value|share|success|diff)/i;
  const numOf = (v) => (isMetric(v) ? v.value : v);
  const fmtNum = (v) => (Math.abs(v) >= 100 || Number.isInteger(v) ? String(Math.round(v * 10) / 10) : String(Math.round(v * 1000) / 1000));
  function barChart(rows, cols) {
    if ((tool && NO_CHART.has(tool.name)) || rows.length < 2 || rows.length > 40) return "";
    const label = cols.find((c) => !SKIP_COL.test(c) && !/url|link|path|file/.test(c)
      && rows.every((r) => r[c] == null || typeof r[c] === "string") && rows.filter((r) => r[c]).length >= rows.length * 0.8);
    if (!label) return "";
    const metrics = cols.filter((c) => c !== label && !SKIP_COL.test(c)
      && rows.filter((r) => typeof numOf(r[c]) === "number" && Number.isFinite(numOf(r[c]))).length >= Math.max(2, rows.length * 0.6))
      .sort((a, b) => Number(PREFER.test(b)) - Number(PREFER.test(a))).slice(0, 8);
    if (!metrics.length) return "";
    // the sample behind each bar (rules: every result says its sample size): an n, duels, rounds or matches column
    const countCol = ["n", "duels", "rounds", "matches", "kills", "buys"].find((c) => cols.includes(c) && rows.some((r) => typeof numOf(r[c]) === "number"));
    const sets = metrics.map((m, i) => {
      const vals = rows.map((r) => numOf(r[m])).map((v) => (typeof v === "number" && Number.isFinite(v) ? v : null));
      const ok = vals.filter((v) => v != null);
      const lo = Math.min(0, ...ok), hi = Math.max(0, ...ok);
      const pctCol = /pct|percent/.test(m) && lo >= 0 && hi <= 100;  // a percentage fills its bar at 100, not at the top value
      const span = pctCol ? 100 : hi - lo || 1;
      const bars = rows.map((r, j) => {
        const v = vals[j];
        const bar = v == null ? "" : `<i class="${v < 0 ? "neg" : "pos"}" style="left:${((Math.min(v, 0) - lo) / span) * 100}%;width:${Math.max(0.5, (Math.abs(v) / span) * 100)}%"></i>`;
        const conf = (isMetric(r[m]) && r[m].confidence ? ` <span class="conf ${esc(r[m].confidence)}">${esc(r[m].confidence)}</span>` : "")
          + (countCol && countCol !== m && numOf(r[countCol]) != null ? ` <span class="conf" title="${esc(words(countCol))}">n ${esc(numOf(r[countCol]))}</span>` : "")
          + (isMetric(r[m]) && r[m].n != null && !countCol ? ` <span class="conf">n ${esc(r[m].n)}</span>` : "");
        return `<div class="hbrow"><span class="hbl" title="${esc(r[label])}">${esc(r[label])}</span><span class="hbt">${lo < 0 ? `<b style="left:${(-lo / span) * 100}%"></b>` : ""}${bar}</span>` +
          `<span class="hbv">${v == null ? "-" : esc(fmtNum(v))}${conf}</span></div>`;
      }).join("");
      return `<div class="hbset" data-m="${i}"${i ? " hidden" : ""}>${bars}</div>`;
    }).join("");
    const pick = metrics.length > 1
      ? `<div class="tabs2 hbpick">${metrics.map((m, i) => `<button type="button" data-m="${i}"${i ? "" : ' class="on"'}>${esc(words(m))}</button>`).join("")}</div>`
      : `<div class="muted small hbname">${esc(words(metrics[0]))}</div>`;
    return `<div class="smbars">${pick}${sets}</div>`;
  }
  document.addEventListener("click", (e) => {
    const b = e.target.closest(".hbpick button");
    if (!b) return;
    const box = b.closest(".smbars");
    box.querySelectorAll(".hbpick button").forEach((x) => x.classList.toggle("on", x === b));
    box.querySelectorAll(".hbset").forEach((x) => { x.hidden = x.dataset.m !== b.dataset.m; });
  });

  function block(v, key, depth = 0) {
    if (Array.isArray(v)) {
      if (!v.length) return '<p class="muted">none</p>';
      if (v.every((x) => x && typeof x === "object" && !Array.isArray(x))) return table(v, depth);
      if (key === "notes" || key === "warnings") return `<ul class="notes">${v.map((n) => `<li>${inline(n)}</li>`).join("")}</ul>`;
      return `<p>${inline(v, key)}</p>`;
    }
    if (v && typeof v === "object" && !isMetric(v)) {
      const simple = [], nested = [];
      for (const [k, x] of Object.entries(v)) {
        if (x && typeof x === "object" && !isMetric(x) && !(Array.isArray(x) && x.every((y) => y == null || typeof y !== "object"))) nested.push([k, x]);
        else simple.push([k, x]);
      }
      let h = simple.length ? `<dl class="kv">${simple.map(([k, x]) => `<dt>${esc(words(k))}</dt><dd>${inline(x, k)}</dd>`).join("")}</dl>` : "";
      for (const [k, x] of nested) {
        if (depth >= 3) h += `<div class="sec2">${esc(words(k))}</div>${inline(x, k)}`;
        else h += `<div class="sec2">${esc(words(k))}</div>${block(x, k, depth + 1)}`;
      }
      return h;
    }
    return `<p>${inline(v, key)}</p>`;
  }

  function renderResult(res) {
    if (typeof res !== "object" || res == null) return `<pre>${esc(res)}</pre>`;
    const { notes, warnings, sample, ...rest } = res;
    let h = "";
    if (sample) {
      const bits = ["rounds", "matches", "n_rounds", "confidence"].filter((k) => sample[k] != null && typeof sample[k] !== "object")
        .map((k) => `${words(k)} ${inline(sample[k], k)}`);
      h += `<p class="muted">Rests on: ${bits.join(", ") || inline(sample, "sample")}</p>`;
    }
    h += block(rest, "", 0);
    if (warnings && warnings.length) h += `<div class="sec2">Warnings</div>${block(warnings, "warnings")}`;
    if (notes && notes.length) h += `<div class="sec2">Notes</div>${block(notes, "notes")}`;
    h += `<details><summary>Raw answer</summary><pre style="white-space:pre-wrap;font-size:12px">${esc(JSON.stringify(res, null, 2))}</pre></details>`;
    return h;
  }

  // --- page -----------------------------------------------------------------------------------------------------------
  // Adding demos asks nothing (it only adds); other changes say in words what they will do.
  const ADDS = new Set(["ingest_demo", "ingest_inbox"]);
  function plainConfirm(t, args) {
    const head = option.label || words(t.name);
    const lines = Object.entries(args).filter(([k]) => !(k in (option.fixed || {})))
      .map(([k, v]) => `  ${words(k)}: ${SECRET.has(k) ? "(hidden)" : Array.isArray(v) ? v.join(", ") : v === true ? "yes" : v}`);
    return `${head}\n\n${lines.join("\n") || "  (nothing to fill in)"}\n\nThis changes what StratMax has stored. Go ahead?`;
  }

  function showTool(t) {
    tool = t;
    const props = t.schema.properties || {}, req = new Set(t.schema.required || []);
    const fields = Object.entries(props).filter(([k]) => !(k in (option.fixed || {}))).map(([k, p]) => field(k, p, req.has(k))).join("");
    $("toolbox").innerHTML = `
      ${option.tools.length > 1 ? `<div class="tabs2">${option.tools.map((x) => `<button data-t="${esc(x.name)}" class="${x.name === t.name ? "on" : ""}">${esc((option.tab_labels || {})[x.name] || words(x.name))}${x.read_only ? "" : " (changes data)"}</button>`).join("")}</div>` : ""}
      <div class="desc">${esc(t.description || "")}</div>
      ${t.read_only ? "" : '<p class="changes">This changes stored data; StratMax asks before it does.</p>'}
      <form>${fields}<button type="submit" class="primary">${t.read_only ? "Show" : "Do it"}</button></form>
      <div class="result" id="result"></div>`;
    $("toolbox").querySelectorAll(".tabs2 button").forEach((b) => (b.onclick = () => showTool(option.tools.find((x) => x.name === b.dataset.t))));
    const form = $("toolbox").querySelector("form");
    form.onsubmit = async (e) => {
      e.preventDefault();
      const args = readForm(form, t);
      const missing = [...req].filter((k) => !(k in args));
      if (missing.length) { $("result").innerHTML = `<p class="err">Fill in: ${esc(missing.map(words).join(", "))}</p>`; return; }
      if (!t.read_only && !ADDS.has(t.name) && !confirm(plainConfirm(t, args))) return;
      $("result").innerHTML = ADDS.has(t.name)
        ? '<p class="spin">Adding demos: 20 to 40 seconds per map. The result shows here when it is done (the import also finishes if you leave this page; the Import button on the Demos page shows progress as it goes).</p>'
        : '<p class="spin">Working... (big reports can take a little while)</p>';
      const url = new URLSearchParams({ o: option.id, t: t.name, ...Object.fromEntries(Object.entries(args).filter(([k, v]) => !(k in (option.fixed || {})) && !SECRET.has(k) && typeof v !== "object")) });
      history.replaceState(null, "", `/${section.id}?${url}`);
      try { $("result").innerHTML = renderResult(await callTool(t.name, args)); }
      catch (err) { $("result").innerHTML = `<p class="err">${esc(err.message)}</p>`; }
    };
    if (t.prefill) {  // a settings form: start from the current values
      callTool(t.prefill, {}).then((cur) => {
        for (const [k, v] of Object.entries(cur || {})) {
          const el = form.elements[k];
          if (!el || v == null) continue;
          el.value = Array.isArray(v) ? v.map((x) => String(x).replace(/^de_/, "")).join(", ") : v;
        }
      }).catch(() => {});
    }
    const ready = [...req].every((k) => params.get(k) || (option.fixed && k in option.fixed)) && t.read_only;
    if (ready && (req.size || !Object.keys(props).length || params.get("o"))) form.requestSubmit();
  }

  function render() {
    section = STRATMAX_MENU.find((s) => s.id === secId);
    const CARDS = (window.STRATMAX_CARDS || {})[secId];  // a page's own cards above its options (Demos, D-127)
    if (!section) { $("content").innerHTML = '<p class="err">No such page.</p>'; return; }
    document.title = `StratMax: ${section.title}`;
    option = section.options.find((o) => o.id === params.get("o")) || null;
    const moved = ((window.STRATMAX_MOVED || {})[secId] || {})[params.get("o")];
    if (!option && moved) { location.replace(`/${moved}${location.search}`); return; }  // an old link (D-131)
    const folded = ((window.STRATMAX_FOLDED || {})[secId] || {})[params.get("o")];
    if (!option && folded) {  // an option folded into another one of this page (D-145): open it on that tool
      const p = new URLSearchParams(location.search);
      p.set("o", folded[0]);
      p.set("t", folded[1]);
      location.replace(`${location.pathname}?${p}`);
      return;
    }
    const shown = section.options.filter((o) => !o.hidden && !o.soon);
    if (!option && !CARDS && shown.length) {  // no page of its own: open its first sub-tab (D-153)
      const first = shown[0];
      location.replace(first.page || `/${section.id}?o=${first.id}`);
      return;
    }
    if (option && option.page && !option.tools.length && !option.cards) { location.replace(option.page); return; }
    const icon = (n) => (window.SMIcon ? window.SMIcon(n) : "");
    let h = option
      ? `<h1 class="pagehead">${icon(option.icon || section.icon)}${esc(option.label)}</h1>`
      : `<h1 class="pagehead">${icon((shown[0] || {}).icon || section.icon)}${esc((shown[0] || {}).label || section.title)}</h1><div id="cards"></div>`;
    if (option) {
      h += `<p class="sub">${option.about ? `${esc(option.about)}. ` : ""}<span class="muted">Hover a field to see what it means.</span></p>`;
      if (option.soon) h += `<div class="toolbox"><p>Not on a page yet: use ${esc(option.soon)} for now.</p></div>`;
      else {
        if (option.page) h += `<p><a href="${esc(option.page)}">Open ${esc(option.label)}</a></p>`;
        if (option.hint) h += `<p class="muted">${esc(option.hint)}</p>`;
        if (option.cards) h += '<div id="cards"></div>';  // an option shown as the page's own cards (D-128)
        if (option.tools.length) h += '<div class="toolbox" id="toolbox"></div>';
      }
    }
    $("content").innerHTML = h;
    if (CARDS && !option) CARDS($("cards"));
    if (option && option.cards && (window.STRATMAX_CARDS || {})[option.cards]) window.STRATMAX_CARDS[option.cards]($("cards"));
    if (option && option.tools.length && !option.soon) {
      showTool(option.tools.find((x) => x.name === params.get("t")) || option.tools[0]);
    }
  }

  if (window.STRATMAX_MENU) render();
  else document.addEventListener("stratmax-menu", render, { once: true });
})();
