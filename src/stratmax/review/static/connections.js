// Settings > Connections (Phase 13, D-120): keys and third-party connections with a status light each.
// Keys go only into the StratMax folder's .env: never shown again, never in the address bar, never logged.
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const token = (document.querySelector('meta[name="stratmax-token"]') || {}).content || "";
  const LIGHT = { grey: "not set", amber: "set, not checked yet", green: "working", red: "the last check failed" };
  const lightText = (c) => (c.id === "steam_profiles" ? { grey: "switched off", amber: "waiting (Steam asked StratMax to slow down)", green: "on" }[c.light] : LIGHT[c.light]);

  async function tool(name, args) {
    const r = await fetch(`/api/tool/${encodeURIComponent(name)}`, {
      method: "POST", headers: { "content-type": "application/json", "x-stratmax-token": token }, body: JSON.stringify(args || {}),
    });
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    return body.result;
  }

  function row(c) {
    const status = `<span class="light ${c.light}" aria-hidden="true"></span><span>${esc(lightText(c))}</span>` +
      (c.last_check && c.last_check.why ? ` <span class="err small">${esc(c.last_check.why)}</span>` : "") +
      (c.last_check && c.last_check.at ? ` <span class="muted small">(checked ${esc(c.last_check.at.replace("T", " "))} UTC)</span>` : "");
    const keyForm = c.key_set === null ? "" : `<form class="keyform" data-id="${esc(c.id)}">
        <input type="password" name="key" autocomplete="off" placeholder="${c.key_set ? "Paste a new key to replace it" : "Paste the key"}" aria-label="${esc(c.label)} key">
        <button type="submit">Save</button>
        ${c.key_set ? '<button type="button" data-act="remove">Remove</button>' : ""}
        ${c.checkable && c.key_set ? '<button type="button" data-act="check">Check</button>' : ""}</form>`;
    // how to get the key: numbered steps, the address in the first step becomes a link (opens a new tab)
    const linked = (s) => (c.link && s.includes(c.link.replace(/^https:\/\//, ""))
      ? esc(s).replace(esc(c.link.replace(/^https:\/\//, "")), `<a href="${esc(c.link)}" target="_blank" rel="noopener noreferrer">${esc(c.link.replace(/^https:\/\//, ""))}</a>`)
      : esc(s));
    const steps = c.steps && c.steps.length
      ? `<details class="howto" ${c.key_set ? "" : "open"}><summary>How to get a key</summary><ol>${c.steps.map((s) => `<li>${linked(s)}</li>`).join("")}</ol></details>`
      : "";
    const getKey = c.steps && c.steps.length ? "" : (c.get_key ? `. Get a key: ${esc(c.get_key)}.` : "");
    return `<div class="card conn"><h2>${esc(c.label)}</h2><div class="state">${status}</div>
      <p class="muted small">${esc(c.used_for)}${getKey}</p>${steps}${keyForm}</div>`;
  }

  // the other connections (D-153: once menu entries of their own under Setup)
  const ic = (n) => (window.SMIcon ? window.SMIcon(n) : "");
  const MORE = `<div class="card conn"><h2>FACEIT sync</h2><p class="muted small">Look every stored demo up on FACEIT: real dates, leagues and match types.</p>
      <div class="optlist"><a href="/setup?o=faceit">${ic("connections")}FACEIT match ids and sync</a></div></div>
    <div class="card conn"><h2>AI connections</h2><p class="muted small">An AI for Ask StratMax, and StratMax's tools in Claude Code or Claude Desktop.</p>
      <div class="optlist"><a href="/ask?connect=1">${ic("ask")}Connect an AI for Ask StratMax</a><a href="/setup?o=connect">${ic("connections")}Connect StratMax to Claude</a></div></div>`;
  function render(res) {
    $("content").innerHTML = `<h1>Connections</h1>
      <p class="sub">Keys are saved only in <code>${esc(res.file)}</code>. StratMax never shows them again, never logs them and never sends them to an AI.</p>
      <div class="cards">${res.connections.map(row).join("")}${MORE}</div>
      <p class="muted small">Lights: grey not set, amber set but not checked, green working, red the last check failed.</p>`;
    document.querySelectorAll(".keyform").forEach((f) => {
      const id = f.dataset.id;
      f.onsubmit = async (e) => {
        e.preventDefault();
        const key = f.key.value.trim();
        if (!key) return;
        try { render(await tool("@connection_key", { service: id, key })); $("status").textContent = "Saved."; }
        catch (err) { $("status").textContent = err.message; }
      };
      f.querySelectorAll("button[data-act]").forEach((b) => (b.onclick = async () => {
        try {
          if (b.dataset.act === "remove") {
            if (!confirm("Remove this key from .env?")) return;
            render(await tool("@connection_key", { service: id, key: "" }));
          } else {
            $("status").textContent = "Checking...";
            const r = await tool("@connection_check", { service: id });
            render(r);
            $("status").textContent = r.ok ? "The key works." : r.why || "The check failed.";
          }
        } catch (err) { $("status").textContent = err.message; }
      }));
    });
  }

  tool("@connections").then(render).catch((e) => { $("content").innerHTML = `<p class="err">${esc(e.message)}</p>`; });
})();
