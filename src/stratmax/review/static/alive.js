// StratMax as an app (Phase 12a, D-108): while this page is open it keeps one connection to StratMax open. When the
// last StratMax page closes, StratMax stops by itself after a few seconds. If StratMax has stopped, say so.
"use strict";
(() => {
  let down = null;
  const banner = document.createElement("div");
  banner.id = "stopped";
  banner.setAttribute("role", "alert");
  banner.textContent = "StratMax has stopped. Start it again with the StratMax shortcut; this page then reloads by itself.";
  banner.style.cssText = "position:fixed;left:0;right:0;top:0;z-index:99;padding:10px 14px;background:#7a1f1f;" +
    "color:#fff;font:600 14px system-ui;text-align:center;display:none";
  document.addEventListener("DOMContentLoaded", () => document.body.appendChild(banner));
  const es = new EventSource("/api/alive");
  let stopped = false;
  es.addEventListener("hello", () => {
    clearTimeout(down);
    down = null;
    if (stopped) location.reload();  // StratMax was started again: start fresh
  });
  es.onerror = () => {
    if (down || stopped) return;
    down = setTimeout(() => { stopped = true; banner.style.display = "block"; }, 3000);
  };
  window.addEventListener("pagehide", () => es.close());

  // After an update the pages are new at once, but StratMax's own code only after a restart (D-136): say so.
  const updated = document.createElement("div");
  updated.setAttribute("role", "status");
  updated.textContent = "StratMax was updated while it was running. Close all StratMax tabs, wait 15 seconds and open "
    + "it again, or parts of the new version won't work yet.";
  updated.style.cssText = "position:fixed;left:0;right:0;bottom:0;z-index:99;padding:9px 14px;background:#7a5a10;"
    + "color:#fff;font:600 13px system-ui;text-align:center;display:none";
  document.addEventListener("DOMContentLoaded", () => document.body.appendChild(updated));
  const check = async () => {
    try {
      const r = await fetch("/api/code");
      if (r.ok && (await r.json()).stale) updated.style.display = "block";
    } catch (e) { /* stopped: the other banner says so */ }
  };
  setTimeout(check, 1500);
  setInterval(check, 60000);
})();
