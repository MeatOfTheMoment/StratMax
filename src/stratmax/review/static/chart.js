// Small SVG charts for the app (Phase 13, D-120): no libraries, works offline.
// SMChart.line(el, opts): one line per series over match index, a crosshair with a tooltip, gaps where a series has
// no point. Colours follow the series (never their rank); text stays in the text colours.
"use strict";
window.SMChart = (() => {
  // categorical slots, dark-surface steps of the reference palette, in their fixed order
  const COLORS = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  function niceTicks(lo, hi, n = 4) {
    if (!(hi > lo)) { hi = lo + 1; }
    const raw = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((s) => s >= raw) || raw;
    // the ticks always cover the data: the first at or below the lowest value, the last at or above the highest
    // (before D-140 the last tick could sit below the highest value, and every point above it was cut off)
    const first = Math.floor(lo / step + 1e-9), last = Math.ceil(hi / step - 1e-9);
    const out = [];
    for (let k = first; k <= Math.max(last, first + 1); k += 1) out.push(Math.round(k * step * 1e6) / 1e6);
    return out;
  }

  function line(el, o) {
    const W = Math.max(320, el.clientWidth || 640), H = o.height || 260;
    const pad = { l: 44, r: 14, t: 12, b: 28 };
    const n = Math.max(1, o.xCount);
    const vals = o.series.flatMap((s) => s.points.map((p) => p.v)).filter((v) => v != null);
    const lo = Math.min(0, ...vals), hi = vals.length ? Math.max(...vals) : 1;
    const ticks = niceTicks(lo, hi);
    const y0 = ticks[0], y1 = ticks[ticks.length - 1];
    const x = (i) => pad.l + (n === 1 ? (W - pad.l - pad.r) / 2 : (i / (n - 1)) * (W - pad.l - pad.r));
    const y = (v) => pad.t + (1 - (v - y0) / (y1 - y0 || 1)) * (H - pad.t - pad.b);
    let g = "";
    for (const t of ticks) {
      g += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${y(t)}" y2="${y(t)}" class="grid"/>` +
        `<text x="${pad.l - 6}" y="${y(t) + 4}" text-anchor="end" class="ax">${esc(o.fmt ? o.fmt(t) : t)}</text>`;
    }
    const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((W - pad.l - pad.r) / 70))));
    for (let i = 0; i < n; i += every) {
      g += `<text x="${x(i)}" y="${H - 8}" text-anchor="middle" class="ax">${esc(o.xLabel ? o.xLabel(i) : i + 1)}</text>`;
    }
    let lines = "";
    for (const s of o.series) {
      let d = "", prev = null;
      for (const p of s.points) {
        if (p.v == null) { prev = null; continue; }
        d += `${prev === null || p.i !== prev + 1 ? "M" : "L"}${x(p.i).toFixed(1)},${y(p.v).toFixed(1)}`;
        prev = p.i;
      }
      lines += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
      lines += s.points.filter((p) => p.v != null).map((p) =>
        `<circle cx="${x(p.i).toFixed(1)}" cy="${y(p.v).toFixed(1)}" r="4" fill="${s.color}" stroke="var(--panel)" stroke-width="2"/>`).join("");
    }
    el.innerHTML = `<div class="chartwrap"><svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${esc(o.title || "chart")}">` +
      `${g}${lines}<line class="cross" x1="0" x2="0" y1="${pad.t}" y2="${H - pad.b}" style="display:none"/>` +
      `<rect class="hit" x="${pad.l - 10}" y="0" width="${W - pad.l - pad.r + 20}" height="${H}" fill="transparent"/></svg>` +
      `<div class="tip" style="display:none"></div></div>`;
    const svg = el.querySelector("svg"), cross = el.querySelector(".cross"), tip = el.querySelector(".tip");
    const nearest = (ev) => {
      const r = svg.getBoundingClientRect(), px = ((ev.clientX - r.left) / r.width) * W;
      return Math.max(0, Math.min(n - 1, Math.round(n === 1 ? 0 : ((px - pad.l) / (W - pad.l - pad.r)) * (n - 1))));
    };
    svg.addEventListener("mousemove", (ev) => {
      const i = nearest(ev);
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.style.display = "";
      const rows = o.series.map((s) => [s, s.points.find((p) => p.i === i)]).filter(([, p]) => p && p.v != null)
        .sort((a, b) => b[1].v - a[1].v);
      tip.innerHTML = `<b>${esc(o.tipTitle ? o.tipTitle(i) : i + 1)}</b>` + (rows.length ? rows.map(([s, p]) =>
        `<div><i style="background:${s.color}"></i>${esc(s.name)} <span class="v">${esc(o.fmt ? o.fmt(p.v) : p.v)}</span>` +
        `${p.n != null ? ` <span class="muted">n ${esc(p.n)}</span>` : ""}</div>`).join("") : '<div class="muted">nobody shown played</div>');
      tip.style.display = "";
      const r = svg.getBoundingClientRect(), left = (x(i) / W) * r.width;
      tip.style.left = `${Math.min(left + 12, r.width - tip.offsetWidth - 4)}px`;
      tip.style.top = "8px";
    });
    svg.addEventListener("mouseleave", () => { cross.style.display = "none"; tip.style.display = "none"; });
    if (o.onClick) svg.addEventListener("click", (ev) => o.onClick(nearest(ev)));
  }

  return { COLORS, line };
})();
