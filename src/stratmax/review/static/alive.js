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
})();
