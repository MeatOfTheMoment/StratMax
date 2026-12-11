// Ask StratMax (Phase 10, D-133): a chat with any AI the user connects, answering from StratMax's own tools.
// Connect an AI: Claude on your Claude plan (Claude Code's own sign-in), an API key (kept only in .env, never shown
// again), or a local model (Ollama, LM Studio). Questions run in the background; the page shows each tool call.
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const token = (document.querySelector('meta[name="stratmax-token"]') || {}).content || "";
  const params = new URLSearchParams(location.search);
  let info = null, provider = "", model = "", conversation = null, busy = false;
  const models = {};

  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": token }, body: JSON.stringify(body || {}) });
    const out = await r.json();
    if (!r.ok) throw new Error(out.error || r.statusText);
    return out;
  }
  async function get(url) {
    const r = await fetch(url);
    const out = await r.json();
    if (!r.ok) throw new Error(out.error || r.statusText);
    return out;
  }

  // A small, safe Markdown subset for answers: everything is escaped first; then bold, code, lists, tables.
  function md(text) {
    const inline = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\[([^\]]+)\]\((https:\/\/[^\s)"<>]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    const lines = String(text || "").replace(/\r/g, "").split("\n");
    let html = "", i = 0;
    while (i < lines.length) {
      const ln = lines[i];
      if (/^\s*\|.*\|\s*$/.test(ln) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
        const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        html += `<table><tr>${cells(ln).map((c) => `<th>${inline(c)}</th>`).join("")}</tr>`;
        i += 2;
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) { html += `<tr>${cells(lines[i]).map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`; i += 1; }
        html += "</table>";
      } else if (/^\s*[-*] /.test(ln)) {
        html += "<ul>";
        while (i < lines.length && /^\s*[-*] /.test(lines[i])) { html += `<li>${inline(lines[i].replace(/^\s*[-*] /, ""))}</li>`; i += 1; }
        html += "</ul>";
      } else if (/^\s*\d+[.)] /.test(ln)) {
        html += "<ol>";
        while (i < lines.length && /^\s*\d+[.)] /.test(lines[i])) { html += `<li>${inline(lines[i].replace(/^\s*\d+[.)] /, ""))}</li>`; i += 1; }
        html += "</ol>";
      } else if (/^#{1,4} /.test(ln)) { html += `<p><b>${inline(ln.replace(/^#+ /, ""))}</b></p>`; i += 1; }
      else if (ln.trim()) {
        const para = [];
        while (i < lines.length && lines[i].trim() && !/^\s*([-*]|\d+[.)]) /.test(lines[i]) && !/^\s*\|/.test(lines[i])) { para.push(inline(lines[i])); i += 1; }
        html += `<p>${para.join("<br>")}</p>`;
      } else i += 1;
    }
    return html;
  }

  const light = (p) => (p.ready ? "green" : p.billing === "local" ? "amber" : "grey");
  const stateText = (p) => {
    if (p.kind === "claude_code") {
      const c = p.claude || {};
      if (!c.installed) return "Claude Code was not found";
      return c.signed_in ? `signed in (${esc(c.plan || "Claude")} plan)` : "not signed in";
    }
    if (p.needs_key) return p.key_set ? "key saved" : "no key yet";
    return "start it on this PC and load a model";
  };

  function connectCard(p) {
    let body = "";
    if (p.kind === "claude_code") {
      body = `<p class="muted small">Uses your own Claude Code and your Claude plan: no API bill. You sign in on Claude's own page; StratMax never sees your login.</p>
        <div class="dm-row"><button data-signin>${p.claude && p.claude.signed_in ? "Sign in again" : "Sign in"}</button><button data-check>Check</button></div>`;
    } else if (p.needs_key) {
      body = `<p class="muted small">Billed per use by the provider.${p.key_url ? ` Get a key: <a href="${esc(p.key_url)}" target="_blank" rel="noopener noreferrer">${esc(p.key_url.replace(/^https:\/\//, ""))}</a>` : ""}</p>
        <form class="keyform" data-key="${esc(p.id)}"><input type="password" name="key" autocomplete="off" placeholder="${p.key_set ? "Paste a new key to replace it" : "Paste the key"}" aria-label="${esc(p.label)} key">
        <button type="submit">Save</button>${p.key_set ? '<button type="button" data-remove>Remove</button>' : ""}</form>`;
    } else {
      body = `<p class="muted small">Free, and nothing leaves this PC. Start ${esc(p.label.split(" (")[0])} and load a model that can call tools (for example Qwen3 or gpt-oss); small models answer less reliably.</p>
        <div class="dm-row"><button data-check>Find its models</button></div>`;
    }
    return `<div class="ai-card" data-id="${esc(p.id)}"><h3><span class="light ${light(p)}"></span>${esc(p.label)}</h3>
      <div class="small">${stateText(p)}</div>${body}<div class="small" data-msg></div></div>`;
  }

  function renderConnect() {
    const list = info.providers.filter((p) => p.enabled);
    $("aiconnect").innerHTML = `<div class="ai-cards">${list.map(connectCard).join("")}</div>
      <ul class="muted small">${info.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>`;
    $("aiconnect").querySelectorAll(".ai-card").forEach((card) => {
      const id = card.dataset.id, msg = (h) => { card.querySelector("[data-msg]").innerHTML = h; };
      const si = card.querySelector("[data-signin]");
      if (si) si.onclick = async () => {
        try { const r = await post("/api/ai/claude/signin", {}); msg(`<span class="won">${esc(r.note)}</span>`); }
        catch (e) { msg(`<span class="err">${esc(e.message)}</span>`); }
      };
      const ck = card.querySelector("[data-check]");
      if (ck) ck.onclick = async () => {
        msg('<span class="spin">Checking...</span>');
        if (info.providers.find((p) => p.id === id).kind === "openai") {
          try { await loadModels(id, true); msg(`<span class="won">${models[id].length} models found</span>`); }
          catch (e) { msg(`<span class="err">${esc(e.message)}</span>`); }
        }
        await load();
      };
      const kf = card.querySelector("form[data-key]");
      if (kf) {
        kf.onsubmit = async (ev) => {
          ev.preventDefault();
          try { await post("/api/ai/key", { provider: id, key: kf.key.value }); kf.key.value = ""; await load(); }
          catch (e) { msg(`<span class="err">${esc(e.message)}</span>`); }
        };
        const rm = kf.querySelector("[data-remove]");
        if (rm) rm.onclick = async () => { await post("/api/ai/key", { provider: id, key: "" }); await load(); };
      }
    });
  }

  async function loadModels(id, force) {
    const p = info.providers.find((x) => x.id === id);
    if (!p) return [];
    if (!force && models[id]) return models[id];
    if (p.kind !== "openai") { models[id] = p.models; return models[id]; }
    if (!p.ready) { models[id] = []; return models[id]; }
    const r = await get(`/api/ai/models?${new URLSearchParams({ provider: id })}`);
    models[id] = r.models;
    return models[id];
  }

  async function renderPicker() {
    const usable = info.providers.filter((p) => p.enabled);
    $("aiprov").innerHTML = usable.map((p) => `<option value="${esc(p.id)}" ${p.id === provider ? "selected" : ""}>${p.ready ? "" : "(not connected) "}${esc(p.label)}</option>`).join("");
    const p = usable.find((x) => x.id === provider);
    let list = [];
    try { list = await loadModels(provider); } catch (e) { list = []; }
    if (!list.includes(model)) model = (p && list.includes(p.model)) ? p.model : (list[0] || "");
    $("aimodel").innerHTML = list.length ? list.map((m) => `<option ${m === model ? "selected" : ""}>${esc(m)}</option>`).join("") : '<option value="">no models found</option>';
    const ready = p && p.ready && (p.kind !== "openai" || model);
    $("aistate").innerHTML = ready ? "" : '<span class="err small">Connect this AI below first.</span>';
    if (!ready) $("aiconnectbox").open = true;
  }

  async function load() {
    try { info = await get("/api/ai/providers"); }
    catch (e) { $("content").innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
    if (!provider) provider = params.get("provider") || info.default;
    renderConnect();
    await renderPicker();
  }

  function answerHtml(a) {
    const tools = a.tool_calls.length
      ? `<details class="ask-tools"><summary>Used ${a.tool_calls.length} StratMax tool${a.tool_calls.length > 1 ? "s" : ""}</summary><ul>${a.tool_calls.map((t) => `<li>${esc(t.name)} ${t.args && Object.keys(t.args).length ? `<code>${esc(JSON.stringify(t.args))}</code>` : ""}${t.error ? ' <span class="err">(error)</span>' : ""}</li>`).join("")}</ul></details>`
      : '<div class="ask-tools">No StratMax tools used: this answer does not rest on your data.</div>';
    const files = (a.files || []).map((f) => `<div class="ask-file">&#128196; <b>${esc(f)}</b>
      <a href="/api/ai/file/${encodeURIComponent(f)}" target="_blank" rel="noopener">Open</a>
      <a href="#" data-reveal="${esc(f)}">Show in folder</a></div>`).join("") +
      // GIF clips the answer made (D-145), from data/exports/clips by name
      (a.clips || []).map((c) => `<figure class="ask-clip"><img src="/clips/${encodeURIComponent(c)}" alt="Replay clip ${esc(c)}" loading="lazy">
        <figcaption class="muted small">${esc(c)} · <a href="/clips/${encodeURIComponent(c)}" target="_blank" rel="noopener">Open</a></figcaption></figure>`).join("");
    return `${md(a.text) || '<p class="muted">(no text)</p>'}${files}${tools}
      <div class="ask-meta"><span>${esc(a.provider_label)} · ${esc(a.model)}</span><span${a.costly ? ' class="err"' : ""}>${esc(a.cost_note)}${a.costly ? " (more than your warning level)" : ""}</span><span>${a.seconds} s</span>
      ${a.local ? "<span>local model: check the numbers against the tools</span>" : ""}</div>
      ${a.stopped ? `<div class="err small">${esc(a.stopped)}</div>` : ""}`;
  }

  // Conversations are kept in this browser (localStorage), so leaving the page or restarting StratMax doesn't lose
  // them. StratMax itself keeps a conversation only while it runs; after a restart the page sends the earlier
  // questions and answers back (and, on the Claude plan, Claude Code's session id) so the AI can carry on.
  const STORE = "stratmax.ask.v1", KEEP = 50;
  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(6)), (b) => b.toString(16).padStart(2, "0")).join("");
  function loadStore() {
    try { const s = JSON.parse(localStorage.getItem(STORE) || "{}"); return { current: s.current || null, convs: Array.isArray(s.convs) ? s.convs : [] }; }
    catch (e) { return { current: null, convs: [] }; }
  }
  const store = loadStore();
  function save() {
    store.convs = store.convs.filter((c) => c.entries.length).sort((a, b) => b.updated - a.updated).slice(0, KEEP);
    try { localStorage.setItem(STORE, JSON.stringify(store)); } catch (e) { /* full or blocked: the chat still works */ }
  }
  const conv = () => store.convs.find((c) => c.id === conversation);
  const when = (t) => new Date(t).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

  // Left column: the chats kept in this browser, newest first; click to open, rename or delete.
  function renderList() {
    const list = store.convs.filter((c) => c.entries.length);
    $("aichats").innerHTML = `<h3>Chats</h3><button id="ainew2" class="primary" style="width:100%;margin-bottom:8px">+ New chat</button>`
      + (list.length ? list.map((c) => `<div class="ask-chat${c.id === conversation ? " on" : ""}" data-id="${esc(c.id)}" title="${esc(c.title)}">
          <span class="t">${esc(c.title)}<span class="when">${esc(when(c.updated))}</span></span>
          <button data-ren title="Rename">&#9998;</button><button data-del title="Delete this chat">&#10005;</button></div>`).join("")
        : '<p class="muted small">Your chats appear here. They are kept in this browser.</p>');
    $("ainew2").onclick = () => { if (!busy) fresh(); };
    $("aichats").querySelectorAll(".ask-chat").forEach((row) => {
      const c = store.convs.find((x) => x.id === row.dataset.id);
      row.onclick = (ev) => { if (!ev.target.closest("button") && !busy) openConversation(c.id); };
      row.querySelector("[data-ren]").onclick = () => {
        const t = prompt("Name this chat", c.title);
        if (t && t.trim()) { c.title = t.trim().slice(0, 120); save(); renderList(); }
      };
      row.querySelector("[data-del]").onclick = () => {
        if (busy && c.id === conversation) return;
        if (!confirm(`Delete the chat "${c.title.slice(0, 60)}" from this browser? Memories saved from it stay.`)) return;
        store.convs = store.convs.filter((x) => x.id !== c.id);
        if (conversation === c.id) { conversation = null; store.current = null; }
        save(); renderLog();
      };
    });
    const c = conv();
    $("aisavemem").style.display = $("aipdf").style.display = c && c.entries.some((e) => e.a) ? "" : "none";
  }

  // Right column: the AI memory, kept in the StratMax folder. Switched-on notes go to the AI with every new chat.
  let mems = [], draft = null;
  async function loadMemory() {
    try { mems = (await get("/api/ai/memory")).memories; } catch (e) { mems = []; }
    renderMemory();
  }
  function renderMemory() {
    const d = draft ? `<div class="ask-mem"><b>New memory</b>${draft.busy ? '<p class="spin small">The AI is writing a summary...</p>' : `
        <input type="text" id="memtitle" value="${esc(draft.title)}" placeholder="Title">
        <textarea id="memtext">${esc(draft.text)}</textarea>
        <div class="small muted">${esc(draft.note || "Edit it, then save.")}</div>
        <div class="dm-row"><button id="memsave" class="primary">Save to memory</button><button id="memcancel">Cancel</button></div>`}</div>` : "";
    $("aimem").innerHTML = `<h3>AI memory</h3>
      <p class="muted small" style="margin-top:0">Notes switched on here go to the AI with every new chat. Kept in your StratMax folder on this PC.</p>${d}`
      + (mems.length ? mems.map((m) => `<div class="ask-mem${m.enabled ? "" : " off"}" data-id="${esc(m.id)}">
          <div class="head"><input type="checkbox" data-on ${m.enabled ? "checked" : ""} title="Use this note"><b>${esc(m.title)}</b>
          <button data-edit title="Edit">&#9998;</button><button data-del title="Delete">&#10005;</button></div>
          <div class="body">${esc(m.text)}</div></div>`).join("")
        : (draft ? "" : '<p class="muted small">No memories yet. Open a chat and press "Save to memory".</p>'));
    if (draft && !draft.busy) {
      $("memsave").onclick = async () => {
        try {
          const body = { title: $("memtitle").value, text: $("memtext").value };
          if (draft.id) await post("/api/ai/memory/update", { id: draft.id, ...body });
          else await post("/api/ai/memory/add", { ...body, conversation: draft.conversation });
          draft = null; await loadMemory();
        } catch (e) { draft.note = e.message; draft.title = $("memtitle").value; draft.text = $("memtext").value; renderMemory(); }
      };
      $("memcancel").onclick = () => { draft = null; renderMemory(); };
    }
    $("aimem").querySelectorAll(".ask-mem[data-id]").forEach((box) => {
      const m = mems.find((x) => x.id === box.dataset.id);
      box.querySelector("[data-on]").onchange = async (ev) => { await post("/api/ai/memory/update", { id: m.id, enabled: ev.target.checked }); await loadMemory(); };
      box.querySelector("[data-edit]").onclick = () => { draft = { id: m.id, title: m.title, text: m.text }; renderMemory(); };
      box.querySelector("[data-del]").onclick = async () => {
        if (!confirm(`Delete the memory "${m.title}"? This cannot be undone.`)) return;
        await post("/api/ai/memory/delete", { id: m.id }); await loadMemory();
      };
    });
  }
  async function saveToMemory() {
    const c = conv();
    if (!c || (draft && draft.busy)) return;
    const history = c.entries.filter((e) => e.a).map((e) => ({ q: e.q, a: e.a.text }));
    draft = { busy: true, conversation: c.id };
    renderMemory();
    try {
      const r = await post("/api/ai/memory/draft", { provider: c.provider, model: c.model, history });
      draft = { title: r.title || c.title.slice(0, 60), text: r.text, conversation: c.id, note: `Written by the AI (${r.cost_note}). Edit it, then save.` };
    } catch (e) {
      draft = { title: c.title.slice(0, 60), text: "", conversation: c.id, note: `The AI could not write a summary (${e.message}); write your own.` };
    }
    renderMemory();
  }

  function entryHtml(e) {
    const a = e.a ? answerHtml(e.a) : e.error ? `<p class="err">${esc(e.error)}</p>` : '<p class="spin">Thinking...</p>';
    return `<div class="ask-q">${md(e.q)}</div><div class="ask-a">${a}</div>`;
  }

  function renderLog() {
    const c = conv();
    $("ailog").innerHTML = c ? c.entries.map(entryHtml).join("") : "";
    renderList();
    const pending = c && c.entries.find((e) => e.job && !e.a && !e.error);
    if (pending && !busy) follow(c, pending, $("ailog").lastElementChild);
  }

  async function follow(c, e, box) {
    busy = true;
    $("aisend").disabled = true;
    try {
      for (;;) {
        let s;
        try { s = await get(`/api/ai/ask/${e.job}`); }
        catch (err) { throw new Error("StratMax restarted before this answer came back: ask again"); }
        if (s.state === "running") {
          const used = s.events.filter((x) => x.type === "tool").map((x) => x.name);
          box.innerHTML = `<p class="spin">${used.length ? `Looking at your data: ${used.map(esc).join(", ")}` : "Thinking..."}</p>`;
          await new Promise((r) => setTimeout(r, 1000));
          continue;
        }
        if (s.state === "error") throw new Error(s.error);
        const a = s.answer;
        e.a = { text: a.text, tool_calls: a.tool_calls, provider_label: a.provider_label, model: a.model, cost_note: a.cost_note,
          costly: a.costly, seconds: a.seconds, local: a.local, stopped: a.stopped, files: a.files || [], clips: a.clips || [] };
        if (a.resume) c.resume = a.resume;
        break;
      }
    } catch (err) {
      e.error = err.message;
    } finally {
      delete e.job;
      c.updated = Date.now();
      save();
      if (conversation === c.id) { box.innerHTML = e.a ? answerHtml(e.a) : `<p class="err">${esc(e.error)}</p>`; box.scrollIntoView({ block: "nearest" }); }
      busy = false;
      $("aisend").disabled = false;
      renderList();
    }
  }

  async function ask() {
    const q = $("aiq").value.trim();
    if (!q || busy) return;
    let c = conv();
    if (!c) {
      conversation = newId();
      c = { id: conversation, provider, model, title: q, updated: Date.now(), entries: [] };
      store.convs.unshift(c);
    }
    store.current = conversation;
    const history = c.entries.filter((e) => e.a).map((e) => ({ q: e.q, a: e.a.text }));
    const e = { q };
    c.entries.push(e);
    c.updated = Date.now();
    save();
    $("aiq").value = "";
    $("ailog").insertAdjacentHTML("beforeend", entryHtml(e));
    const box = $("ailog").lastElementChild;
    try {
      const r = await post("/api/ai/ask", { question: q, provider: c.provider, model: c.model, conversation, history, resume: c.resume || null });
      e.job = r.job;
      save();
    } catch (err) {
      e.error = err.message;
      save();
      box.innerHTML = `<p class="err">${esc(err.message)}</p>`;
      return;
    }
    follow(c, e, box);
  }

  // Save as PDF: the chat as a plain, light page in a hidden frame, then the browser's print window ("Save as PDF").
  // Nothing leaves this PC; tool lists are left out, the answer's source line stays.
  function savePdf() {
    const c = conv();
    if (!c) return;
    const body = c.entries.filter((e) => e.a).map((e) => `<div class="q">${md(e.q)}</div><div class="a">${md(e.a.text)}
      <div class="meta">${esc(e.a.provider_label)} · ${esc(e.a.model)} · ${e.a.tool_calls.length} StratMax tool${e.a.tool_calls.length === 1 ? "" : "s"}${e.a.stopped ? ` · ${esc(e.a.stopped)}` : ""}</div></div>`).join("");
    const doc = `<!DOCTYPE html><html><head><meta charset="utf-8"><title>${esc(c.title.slice(0, 80))}</title><style>
      body{font:13px/1.45 system-ui,sans-serif;color:#111;margin:24px} h1{font-size:18px;margin:0 0 2px} .when{color:#666;margin-bottom:16px}
      .q{background:#e8eef6;border-radius:6px;padding:6px 10px;margin:14px 0 6px;font-weight:600} .q p,.a p{margin:4px 0}
      .a{padding:0 4px} .meta{color:#777;font-size:11px;margin-top:4px} table{border-collapse:collapse;margin:6px 0}
      th,td{border-bottom:1px solid #ccc;padding:3px 8px;text-align:left} ul,ol{margin:4px 0;padding-left:20px} a{color:#1a4c8a}
      .q,.a{break-inside:avoid-page} @page{margin:14mm}</style></head><body><h1>${esc(c.title)}</h1>
      <div class="when">StratMax chat, ${esc(new Date(c.updated).toLocaleString())}</div>${body}</body></html>`;
    const f = document.createElement("iframe");
    f.style.cssText = "position:fixed;width:0;height:0;border:0;right:0;bottom:0";
    document.body.appendChild(f);
    f.contentDocument.open(); f.contentDocument.write(doc); f.contentDocument.close();
    setTimeout(() => { f.contentWindow.focus(); f.contentWindow.print(); setTimeout(() => f.remove(), 60000); }, 300);
  }

  async function openConversation(id) {
    const c = store.convs.find((x) => x.id === id);
    conversation = c ? c.id : null;
    store.current = conversation;
    save();
    if (c && info && info.providers.some((p) => p.id === c.provider && p.enabled)) { provider = c.provider; model = c.model; await renderPicker(); }
    renderLog();
  }

  $("content").innerHTML = `<h1>Ask StratMax</h1>
    <p class="sub">Ask about your demos in plain language. The AI answers from StratMax's own tools and says how many rounds each answer rests on.</p>
    <div class="ask-wrap"><aside class="ask-side" id="aichats"></aside><div>
    <div class="ask-top"><label class="small">AI <select id="aiprov"></select></label><label class="small">Model <select id="aimodel"></select></label>
      <button id="ainew">New chat</button><button id="aipdf" style="display:none" title="Opens the print window: choose Save as PDF">Save as PDF</button><button id="aisavemem" style="display:none" title="The AI writes a short summary of this chat; you edit it before it is saved">Save to memory</button><span id="aistate"></span></div>
    <div class="ask-log" id="ailog"></div>
    <div class="ask-form"><textarea id="aiq" placeholder="For example: Which map do we lose most pistol rounds on, and how sure is that? (Enter sends, Shift+Enter for a new line, start a line with * or 1. for a list)"></textarea><button id="aisend" class="primary">Ask</button></div>
    </div><aside class="ask-side" id="aimem"></aside></div>
    <details id="aiconnectbox" style="margin-top:18px" ${params.get("connect") ? "open" : ""}><summary><b>Connect an AI</b></summary><div id="aiconnect"><p class="spin">Loading...</p></div></details>`;
  $("aisend").onclick = ask;
  $("ailog").addEventListener("click", async (ev) => {
    const a = ev.target.closest("[data-reveal]");
    if (!a) return;
    ev.preventDefault();
    try { await post("/api/ai/file-reveal", { name: a.dataset.reveal }); } catch (e) { a.textContent = e.message; }
  });
  // Enter sends; Shift+Enter makes a new line. On a list line ("* ", "- ", "1. ") Enter starts the next item, and
  // Enter on an empty item ends the list.
  $("aiq").onkeydown = (e) => {
    if (e.key !== "Enter" || e.shiftKey || e.isComposing) return;
    const ta = e.target, pos = ta.selectionStart, before = ta.value.slice(0, pos);
    const line = before.slice(before.lastIndexOf("\n") + 1);
    const m = line.match(/^(\s*)([-*]|(\d+)([.)]))\s(.*)$/);
    e.preventDefault();
    if (!m || e.ctrlKey) { ask(); return; }
    if (!m[5].trim()) {  // empty item: end the list
      ta.value = before.slice(0, before.length - line.length) + ta.value.slice(pos);
      ta.selectionStart = ta.selectionEnd = pos - line.length;
      return;
    }
    const next = `\n${m[1]}${m[3] ? `${Number(m[3]) + 1}${m[4]}` : m[2]} `;
    ta.value = before + next + ta.value.slice(pos);
    ta.selectionStart = ta.selectionEnd = pos + next.length;
  };
  // A different AI or model starts a new conversation (the old one stays in the list).
  const fresh = () => { conversation = null; store.current = null; save(); renderLog(); };
  $("aiprov").onchange = async (e) => { provider = e.target.value; model = ""; fresh(); await renderPicker(); };
  $("aimodel").onchange = (e) => { model = e.target.value; fresh(); };
  $("ainew").onclick = () => { if (!busy) fresh(); };
  $("aisavemem").onclick = saveToMemory;
  $("aipdf").onclick = savePdf;
  conversation = store.current;
  loadMemory();
  load().then(() => openConversation(conversation));
})();
