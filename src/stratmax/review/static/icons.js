// Line icons for the top tabs, sub-tabs and card titles (D-153): drawn here, no icon font, works offline.
// SMIcon(name) gives an inline <svg> that takes the text colour; unknown names give "".
"use strict";
window.SMIcon = (() => {
  const P = {
    home: '<path d="M3 11 12 4l9 7"/><path d="M5.5 9.5V20h13V9.5"/><path d="M10 20v-5.5h4V20"/>',
    ask: '<path d="M4 5.5h16v10H10l-4.5 4v-4H4z"/><path d="M8.5 9.5h7M8.5 12.5h4.5"/>',
    demos: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 9h18M3 15h18M7 5v4M12 5v4M17 5v4M7 15v4M12 15v4M17 15v4"/>',
    myteam: '<path d="M12 3 4.5 6v5.5c0 4.6 3.2 8 7.5 9.5 4.3-1.5 7.5-4.9 7.5-9.5V6z"/><path d="m8.8 12 2.2 2.2 4.4-4.4"/>',
    players: '<circle cx="12" cy="8" r="3.6"/><path d="M4.5 20.5c.6-4 3.6-6.3 7.5-6.3s6.9 2.3 7.5 6.3"/>',
    opponents: '<path d="M4 4l9.5 9.5M4 4h4M4 4v4"/><path d="M20 4l-9.5 9.5M20 4h-4M20 4v4"/><path d="M6.5 15.5l2 2M5 19l2.5-2.5M17.5 15.5l-2 2M19 19l-2.5-2.5"/>',
    maps: '<path d="M3.5 6.5 9 4l6 2.5L20.5 4v13.5L15 20l-6-2.5L3.5 20z"/><path d="M9 4v13.5M15 6.5V20"/>',
    benchmarks: '<path d="M4 20h16"/><rect x="5.5" y="12" width="3" height="6"/><rect x="10.5" y="8" width="3" height="10"/><rect x="15.5" y="4.5" width="3" height="13.5"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7M16.8 16.8l1.7 1.7M5.5 18.5l1.7-1.7M16.8 7.2l1.7-1.7"/><circle cx="12" cy="12" r="6.3"/>',
    library: '<path d="M3.5 7V18.5h17V8.5H11L9 6H3.5z"/><path d="M3.5 10.5h17"/>',
    report: '<path d="M6 3.5h8.5L18.5 7.5v13H6z"/><path d="M14.5 3.5v4h4"/><path d="M9 16.5v-3M12 16.5v-5.5M15 16.5v-2"/>',
    replay: '<circle cx="12" cy="12" r="8.5"/><path d="M10 8.5v7l5.5-3.5z"/>',
    dashboard: '<rect x="3.5" y="3.5" width="7.5" height="9" rx="1.2"/><rect x="13" y="3.5" width="7.5" height="5.5" rx="1.2"/><rect x="3.5" y="14.5" width="7.5" height="6" rx="1.2"/><rect x="13" y="11" width="7.5" height="9.5" rx="1.2"/>',
    roster: '<circle cx="9" cy="8.5" r="3"/><path d="M3 19.5c.5-3.3 2.8-5.2 6-5.2s5.5 1.9 6 5.2"/><circle cx="16.5" cy="8" r="2.4"/><path d="M16.5 13.2c2.6 0 4.2 1.7 4.6 4.6"/>',
    economy: '<circle cx="12" cy="12" r="8.5"/><path d="M14.8 9c-.4-1-1.5-1.6-2.8-1.6-1.6 0-2.8.8-2.8 2.1 0 3 5.8 1.6 5.8 4.6 0 1.3-1.3 2.2-3 2.2-1.4 0-2.6-.7-3-1.8M12 5.8v1.6M12 16.9v1.5"/>',
    pressure: '<path d="M4 16.5a8 8 0 1 1 16 0"/><path d="m12 16.5 4-5.5"/><circle cx="12" cy="16.5" r="1.3"/><path d="M6.5 12.5l1 .6M12 8.5v1.2M17.5 12.5l-1 .6"/>',
    profile: '<rect x="3.5" y="5" width="17" height="14" rx="2"/><circle cx="9" cy="11" r="2.2"/><path d="M5.8 16.5c.4-1.8 1.6-2.8 3.2-2.8s2.8 1 3.2 2.8M14.5 10h3.5M14.5 13.5h3.5"/>',
    stats: '<path d="M4 4v16h16"/><path d="m7.5 15 3.5-4 3 2.5 5-6.5"/>',
    grades: '<circle cx="12" cy="9" r="5.5"/><path d="m9 13.8-1.5 6.7 4.5-2.4 4.5 2.4-1.5-6.7"/><path d="m12 6.3.9 1.8 2 .3-1.4 1.4.3 2-1.8-1-1.8 1 .3-2-1.4-1.4 2-.3z"/>',
    skills: '<circle cx="12" cy="12" r="7.5"/><circle cx="12" cy="12" r="2.5"/><path d="M12 2.5v4M12 17.5v4M2.5 12h4M17.5 12h4"/>',
    compare: '<path d="M12 4v16M6 20h12"/><path d="M5 7.5h14"/><path d="m5 7.5-2.5 6h5zM19 7.5l-2.5 6h5z"/>',
    mistakes: '<path d="M5.5 21V4"/><path d="M5.5 4.5h12l-2.5 4 2.5 4h-12"/>',
    buys: '<path d="M3 4.5h2.5l2.2 11h10.8l2-7.5H6.6"/><circle cx="9.5" cy="19" r="1.4"/><circle cx="17" cy="19" r="1.4"/>',
    recruit: '<circle cx="10" cy="8.5" r="3.4"/><path d="M3.5 20c.5-3.7 3.1-5.9 6.5-5.9 1.5 0 2.8.4 3.9 1.2"/><path d="M18 13.5v6M15 16.5h6"/>',
    teams: '<path d="M12 3 5 5.8v5.4c0 4.4 3 7.6 7 9 4-1.4 7-4.6 7-9V5.8z"/><path d="M12 3v17.2M5 11h14"/>',
    habits: '<path d="M4.5 10a7.5 7.5 0 0 1 13.2-3.8L20 8.5"/><path d="M20 4v4.5h-4.5"/><path d="M19.5 14a7.5 7.5 0 0 1-13.2 3.8L4 15.5"/><path d="M4 20v-4.5h4.5"/>',
    heatmap: '<path d="M12 21c-3.9 0-6.5-2.6-6.5-6.2 0-3.3 2.3-5.2 3.5-7.8.9 1.6 1.9 2.5 3 2.8C12 7 13 4.8 14.6 3c.6 3.6 3.9 6.2 3.9 11.2 0 4-2.7 6.8-6.5 6.8z"/><path d="M12 21c-1.8 0-3-1.2-3-2.9 0-1.8 1.6-2.7 2.3-4.3 1.6 1.4 3.7 2.5 3.7 4.3 0 1.7-1.2 2.9-3 2.9z"/>',
    search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m15.5 15.5 5 5"/>',
    board: '<rect x="3.5" y="3.5" width="17" height="17" rx="2"/><path d="M7 16.5c2-4 4-4.5 5.5-3s3 1 4.5-3.5"/><path d="m15 9.5 2 .5.5-2"/><path d="M7 7.5l2 2M9 7.5l-2 2"/>',
    editor: '<path d="M14.5 5.5l4 4L8 20H4v-4z"/><path d="m12.5 7.5 4 4"/>',
    steps: '<path d="M9.5 6.5h10M9.5 12h10M9.5 17.5h10"/><path d="m4 6.5 1.2 1.2L7.4 5.4M4 12l1.2 1.2 2.2-2.3"/><circle cx="5.6" cy="17.5" r="1.4"/>',
    divisions: '<path d="M7.5 4h9v4.5a4.5 4.5 0 0 1-9 0z"/><path d="M7.5 5.5H4.5c0 2.5 1.3 4 3.3 4.3M16.5 5.5h3c0 2.5-1.3 4-3.3 4.3"/><path d="M12 13v3.5M8.5 20h7M9.5 20l.8-3.5h3.4l.8 3.5"/>',
    connections: '<path d="M9 7V3.5M15 7V3.5"/><path d="M6.5 7h11v3.5a5.5 5.5 0 0 1-11 0z"/><path d="M12 16v4.5"/>',
    inbox: '<path d="M3.5 13.5 6 5h12l2.5 8.5V19h-17z"/><path d="M3.5 13.5H8.5l1 2.2h5l1-2.2h5"/>',
    storage: '<ellipse cx="12" cy="6" rx="7.5" ry="2.8"/><path d="M4.5 6v12c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8V6"/><path d="M4.5 12c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8"/>',
    checks: '<circle cx="12" cy="12" r="8.5"/><path d="m8 12.2 2.8 2.8 5.2-5.6"/>',
    match: '<path d="M4 4l9.5 9.5M4 4h4M4 4v4"/><path d="M20 4l-9.5 9.5M20 4h-4M20 4v4"/><path d="M6.5 15.5l2 2M5 19l2.5-2.5M17.5 15.5l-2 2M19 19l-2.5-2.5"/>',
    calendar: '<rect x="3.5" y="5" width="17" height="15.5" rx="2"/><path d="M3.5 9.5h17M8 3v4M16 3v4"/><path d="M8 13.5h2M14 13.5h2M8 17h2"/>',
    alert: '<path d="M12 4 2.8 19.5h18.4z"/><path d="M12 10v4.5M12 17v.5"/>',
    next: '<circle cx="12" cy="12" r="8.5"/><path d="M8.5 12h7M12.5 8.5 16 12l-3.5 3.5"/>',
    map: '<path d="M3.5 6.5 9 4l6 2.5L20.5 4v13.5L15 20l-6-2.5L3.5 20z"/><path d="M9 4v13.5M15 6.5V20"/>',
    history: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    download: '<path d="M12 4v11M7.5 10.5 12 15l4.5-4.5"/><path d="M4.5 16.5V20h15v-3.5"/>',
    play: '<path d="M7 4.5v15L19.5 12z"/>',
  };
  return (name, cls = "ic") => (P[name]
    ? `<svg class="${cls}" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${P[name]}</svg>`
    : "");
})();
