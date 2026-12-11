"""Division presets from FACEIT: a preset's championships per season, its teams and their matches (Phase 6 step 5,
D-130).

Checked with the owner's key (2026-12-03): the ESEA organizer's championship list holds cups and qualifiers, not the
league seasons, and `championships/{id}` is 404 for a season; but a known id's `matches?type=past` works (teams with
FACEIT team ids, rosters with Steam ids, no map: that is in `matches/{id}`). So a preset's championships are found:
- linked stored matches (`faceit_matches`),
- my roster's FACEIT histories and those of a few players from the preset's own benchmark demos,
- match room links the owner pastes for the preset (`data/faceit_divisions.json`).
Each championship is placed by its name, `S<season> <region> <division> <rest>`, so nothing is hard-coded per season.
FACEIT's scoreboard view only: never mixed into demo numbers. Which teams and maps to collect is the owner's choice.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from stratmax.benchmarks import wantlist as W
from stratmax.benchmarks.presets import Preset, load_presets
from stratmax.faceit.client import FaceitClient, FaceitError
from stratmax.services import faceit as F
from stratmax.services import faceit_next as FN
from stratmax.services import faceit_scout as FS
from stratmax.services import wantlist as WL
from stratmax.services.core import App
from stratmax.storage import catalog

SOURCE = "from FACEIT, scoreboard only"
LIST_TTL_S = 6 * 3600  # a season's finished matches: asked again a few times a day
MAX_MATCHES = 1000  # per championship (Advanced NA S59 regular season: 424)
SAMPLE_PLAYERS = 8  # players from the preset's newest benchmark demos whose histories are read
TEAM_DETAILS = 30  # a team's matches looked up for the map played
MAX_PASTED = 30
NAME = re.compile(
    r"^\s*S(?P<season>\d{1,3})\s+(?P<region>[A-Za-z]{2,4})\s+"
    r"(?P<division>Open\s?10|Open|Entry|Intermediate|Main|Advanced|Challenger|Premier)\b(?P<rest>.*)$",
    re.I,
)


# --- pure helpers -----------------------------------------------------------------------------------------------------
def read_name(name: str | None) -> dict[str, Any] | None:
    """Pure: season, region, division and stage from a championship name like 'S59 NA Advanced Central - Regular
    Season'; None when the name does not read that way."""
    m = NAME.match(name or "")
    if not m:
        return None
    rest = m.group("rest").strip(" -")
    return {
        "season": int(m.group("season")),
        "region": m.group("region").upper(),
        "division": re.sub(r"\s+", "", m.group("division")).lower(),
        "stage": "playoffs" if "playoff" in rest.lower() else "regular season",
        "rest": rest,
    }


def division_key(p: Preset) -> str | None:
    """Pure: 'advanced' for a preset whose division is 'ESEA Advanced' (None for tier 1 and the like)."""
    d = (p.division or "").strip()
    if not d:
        return None
    d = re.sub(r"^ESEA\s+", "", d, flags=re.I)
    return re.sub(r"\s+", "", d).lower() or None


def fits(p: Preset, parsed: dict[str, Any] | None) -> bool:
    key = division_key(p)
    return bool(parsed and key and parsed["division"] == key and parsed["region"] == (p.region or "").upper())


def _side(match: dict[str, Any], side: str) -> dict[str, Any]:
    teams = match.get("teams") if isinstance(match.get("teams"), dict) else {}
    t = teams.get(side)
    return t if isinstance(t, dict) else {}


def _bye(t: dict[str, Any]) -> bool:
    return t.get("type") == "bye" or str(t.get("name") or "").lower() == "bye"


def _finished(match: dict[str, Any]) -> bool:
    """Played and done: finished, and not a bye (a bye is no match, so it is no record and no demo)."""
    return str(match.get("status") or "").lower() == "finished" and not any(
        _bye(_side(match, s)) for s in ("faction1", "faction2")
    )


def teams_table(matches: list[dict[str, Any]], stored: set[str]) -> list[dict[str, Any]]:
    """Pure: every team of these FACEIT matches with its record and how many of its matches are stored (by FACEIT
    match id). Byes and unfinished matches are left out; a forfeit counts in the record."""
    out: dict[str, dict[str, Any]] = {}
    for m in matches:
        if not _finished(m):
            continue
        res = m.get("results") if isinstance(m.get("results"), dict) else {}
        for side in ("faction1", "faction2"):
            t = _side(m, side)
            tid = str(t.get("faction_id") or "")
            if not tid:
                continue
            row = out.setdefault(
                tid, {"team_id": tid, "name": t.get("name"), "played": 0, "won": 0, "lost": 0, "stored": 0}
            )
            row["played"] += 1
            if res.get("winner") == side:
                row["won"] += 1
            elif res.get("winner") in ("faction1", "faction2"):
                row["lost"] += 1
            if str(m.get("match_id")) in stored:
                row["stored"] += 1
    return sorted(out.values(), key=lambda r: (-r["won"], r["lost"], str(r["name"] or "").lower()))


def team_rows(matches: list[dict[str, Any]], team_id: str) -> list[tuple[dict[str, Any], str]]:
    """Pure: (match, our side) for each finished match of one team, newest first."""
    rows = []
    for m in matches:
        if not _finished(m):
            continue
        for side in ("faction1", "faction2"):
            if str(_side(m, side).get("faction_id") or "") == team_id:
                rows.append((m, side))
    return sorted(rows, key=lambda r: -(r[0].get("started_at") or r[0].get("finished_at") or 0))


# --- championships found ----------------------------------------------------------------------------------------------
def _store(app: App):
    return app.layout.root / "faceit_divisions.json"


def load_pasted(app: App) -> dict[str, Any]:
    """{"presets": {preset: [championship ids]}, "names": {id: name}}."""
    try:
        d = json.loads(_store(app).read_text(encoding="utf-8"))
    except OSError, ValueError:
        d = {}
    presets = d.get("presets") if isinstance(d.get("presets"), dict) else {}
    names = d.get("names") if isinstance(d.get("names"), dict) else {}
    return {
        "presets": {
            str(k): [str(x) for x in v if isinstance(x, str)][:MAX_PASTED]
            for k, v in presets.items()
            if isinstance(v, list)
        },
        "names": {str(k): str(v) for k, v in names.items() if isinstance(v, str)},
    }


def _save(app: App, d: dict[str, Any]) -> None:
    path = _store(app)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _benchmark_players(app: App, preset: str, n: int = SAMPLE_PLAYERS) -> list[str]:
    """Up to n Steam ids from the preset's newest benchmark demos, one per team per match, so several teams show."""
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT mp.steamid, mp.team_key, m.match_id FROM match_scopes s JOIN matches m USING (match_id) "
            "JOIN match_players mp USING (match_id) WHERE s.scope = 'benchmark' AND s.preset_id = ? "
            "ORDER BY m.played_at DESC NULLS LAST, mp.rounds_played DESC NULLS LAST",
            [preset],
        ).fetchall()
    seen_teams: set[tuple[str, str]] = set()
    out: list[str] = []
    for sid, key, mid in rows:
        if (mid, str(key)) in seen_teams or str(sid) in out:
            continue
        seen_teams.add((mid, str(key)))
        out.append(str(sid))
        if len(out) >= n:
            break
    return out


def _from_histories(client: FaceitClient, steamids: list[str], now: float) -> dict[str, str]:
    out: dict[str, str] = {}
    for sid in steamids:
        try:
            p = FS.player(client, sid)
            if not (p and p.get("player_id")):
                continue
            for it in FS.history(client, str(p["player_id"]), now):
                if str(it.get("competition_type") or "").lower() == "championship" and it.get("competition_id"):
                    out.setdefault(str(it["competition_id"]), str(it.get("competition_name") or ""))
        except FaceitError:
            continue  # one player's history missing leaves the others
    return out


def found_championships(
    app: App, p: Preset, client: FaceitClient, now: float | None = None
) -> dict[str, dict[str, Any]]:
    """Championship id -> {name, parsed, from} for every championship of this preset that StratMax can find."""
    F.ensure_schema(app)
    now = now or time.time()
    names: dict[str, tuple[str, str]] = {}
    with catalog.read(app.layout, app.timeout) as con:
        for cid, cname in con.execute(
            "SELECT DISTINCT competition_id, competition_name FROM faceit_matches WHERE competition_id IS NOT NULL"
        ).fetchall():
            names.setdefault(str(cid), (str(cname or ""), "stored matches"))
    pasted = load_pasted(app)
    for cid in pasted["presets"].get(p.id, []):
        names.setdefault(cid, (pasted["names"].get(cid, ""), "pasted link"))
    for cid, cname in _from_histories(client, sorted(FN._roster(app)), now).items():
        names.setdefault(cid, (cname, "my players' FACEIT histories"))
    for cid, cname in _from_histories(client, _benchmark_players(app, p.id), now).items():
        names.setdefault(cid, (cname, "benchmark players' FACEIT histories"))
    out = {}
    for cid, (cname, src) in names.items():
        parsed = read_name(cname)
        if fits(p, parsed):
            out[cid] = {"id": cid, "name": cname, "parsed": parsed, "from": src}
    return out


def _matches(client: FaceitClient, cid: str) -> tuple[list[dict[str, Any]], bool]:
    """A championship's finished matches, and whether FACEIT stopped answering before the end. Checked 2026-12-03:
    for a season of 600+ matches, offset 600 answers 400 instead of an empty page, so a 400 after the first page
    ends the list (marked as possibly cut short when the last page was full)."""
    out: list[dict[str, Any]] = []
    while len(out) < MAX_MATCHES:
        try:
            page = (
                client.get(
                    f"championships/{cid}/matches", {"type": "past", "offset": len(out), "limit": 100}, LIST_TTL_S
                ).get("items")
                or []
            )
        except FaceitError as exc:
            if out and exc.status == 400:
                return out, len(out) % 100 == 0
            raise
        out += page
        if len(page) < 100:
            return out, False
    return out, True


def _stored_ids(app: App) -> dict[str, str]:
    """FACEIT match id -> stored match id."""
    with catalog.read(app.layout, app.timeout) as con:
        return {
            str(f): str(m) for f, m in con.execute("SELECT faceit_match_id, match_id FROM faceit_matches").fetchall()
        }


def _preset(app: App, preset: str) -> Preset:
    ps = load_presets(app.settings.config_dir)
    p = ps.get(preset)
    if p is None:
        raise ValueError(f"no preset {preset!r}")
    if not division_key(p):
        raise ValueError(f"{p.name} is not a FACEIT division (it has no division set)")
    return p


def faceit_presets(app: App) -> list[dict[str, Any]]:
    """The presets that are divisions (and can be found on FACEIT by name)."""
    return [
        {"id": p.id, "name": p.name, "division": p.division, "region": p.region}
        for p in load_presets(app.settings.config_dir).values()
        if division_key(p)
    ]


# --- the view ---------------------------------------------------------------------------------------------------------
def division(
    app: App,
    preset: str,
    season: int | None = None,
    team: str | None = None,
    client: FaceitClient | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """One preset's season on FACEIT: its championships, its teams with their record and stored matches, and (with
    `team`, a FACEIT team id or name) that team's matches with the map played, stored or a match room link."""
    p = _preset(app, preset)
    client = client or F.make_client(app)
    found = found_championships(app, p, client, now)
    seasons = sorted({c["parsed"]["season"] for c in found.values()}, reverse=True)
    base = {
        "preset": p.id,
        "name": p.name,
        "source": SOURCE,
        "seasons": seasons,
        "notes": [
            "ESEA seasons cannot be listed by FACEIT's API: these championships were found in stored matches, "
            "FACEIT histories of your players and of the preset's benchmark players, and links pasted here. "
            "Missing one (a new season, playoffs)? Paste a match room link from it.",
            "Demos are downloaded by hand in each match room; StratMax links them to FACEIT on import.",
        ],
    }
    if not seasons:
        return {**base, "season": None, "championships": [], "teams": [], "team": None}
    chosen = int(season) if season is not None else seasons[0]
    if chosen not in seasons:
        raise ValueError(f"no season {chosen} found for {p.name}: found {', '.join(map(str, seasons))}")
    comps = sorted(
        (c for c in found.values() if c["parsed"]["season"] == chosen),
        key=lambda c: (c["parsed"]["stage"] != "regular season", c["name"]),
    )
    matches: list[dict[str, Any]] = []
    champ_rows = []
    for c in comps:
        try:
            ms, cut = _matches(client, c["id"])
        except FaceitError as exc:
            champ_rows.append({**_champ(c), "matches": None, "error": str(exc)})
            continue
        for m in ms:
            m["_stage"] = c["parsed"]["stage"]
            m["_championship"] = c["name"]
        matches += ms
        row = {**_champ(c), "matches": sum(_finished(m) for m in ms)}
        if cut:
            row["note"] = f"FACEIT gave the first {len(ms)} matches only"
        champ_rows.append(row)
    stored = _stored_ids(app)
    targets = (_targets(app).get(p.id) or {}).get("teams") or []
    table = teams_table(matches, set(stored))
    for r in table:
        r["target"] = any(W.same_team(str(r["name"] or ""), t) for t in targets)
    pick = _team(table, team) if team else None
    return {
        **base,
        "season": chosen,
        "championships": champ_rows,
        "teams": table,
        "targets": targets,
        "team": _team_view(client, matches, pick, stored) if pick else None,
    }


def _champ(c: dict[str, Any]) -> dict[str, Any]:
    return {"id": c["id"], "name": c["name"], "stage": c["parsed"]["stage"], "from": c["from"]}


def _team(table: list[dict[str, Any]], team: str) -> dict[str, Any]:
    t = (team or "").strip()
    for r in table:
        if r["team_id"] == t:
            return r
    hits = [r for r in table if W.same_team(str(r["name"] or ""), t)]
    if len(hits) == 1:
        return hits[0]
    raise ValueError(f"no team {t!r} in this season" if not hits else f"{t!r} fits several teams: use the team id")


def _team_view(
    client: FaceitClient, matches: list[dict[str, Any]], team: dict[str, Any], stored: dict[str, str]
) -> dict[str, Any]:
    rows = []
    for k, (m, side) in enumerate(team_rows(matches, team["team_id"])):
        other = "faction2" if side == "faction1" else "faction1"
        res = m.get("results") if isinstance(m.get("results"), dict) else {}
        maps: list[dict[str, Any]] = []
        if k < TEAM_DETAILS and m.get("demo_url"):
            try:
                d = client.get(f"matches/{m['match_id']}", ttl=F.MATCH_TTL_S)
                maps = [{"map": mp, "won": w} for mp, w in FS.maps_of(d, side)]
            except FaceitError:
                maps = []
        rows.append(
            {
                "date": F._when(m.get("started_at") or m.get("finished_at")),
                "opponent": _side(m, other).get("name"),
                "opponent_id": _side(m, other).get("faction_id"),
                "stage": m.get("_stage"),
                "result": "win" if res.get("winner") == side else "loss",
                "maps": maps,
                "demo": bool(m.get("demo_url")),
                "stored_match": stored.get(str(m.get("match_id"))),
                "match_room": str(m.get("faceit_url") or "").replace("{lang}", "en") or None,
            }
        )
    return {"team_id": team["team_id"], "name": team["name"], "target": team.get("target"), "matches": rows}


def _targets(app: App) -> dict[str, dict[str, Any]]:
    return WL.get_targets(app)


# --- changes ----------------------------------------------------------------------------------------------------------
def add_link(app: App, preset: str, text: str, client: FaceitClient | None = None) -> dict[str, Any]:
    """Keep a pasted FACEIT match room (or championship) link's championship for this preset, checked by name."""
    p = _preset(app, preset)
    kind, fid = FN.parse_link(text)
    client = client or F.make_client(app)
    try:
        if kind == "match":
            d = client.get(f"matches/{fid}", ttl=F.MATCH_TTL_S)
        else:
            d = (
                client.get(f"championships/{fid}/matches", {"type": "past", "limit": 1}, ttl=LIST_TTL_S).get("items")
                or [{}]
            )[0]
        cid = d.get("competition_id") or (fid if kind == "championship" else None)
        cname = d.get("competition_name")
    except FaceitError as exc:
        raise ValueError(f"FACEIT has no {kind} {fid} ({exc})") from exc
    if not cid or str(d.get("competition_type") or "championship").lower() != "championship":
        raise ValueError("that match is not part of a league or tournament on FACEIT")
    parsed = read_name(cname)
    if not fits(p, parsed):
        raise ValueError(f"that is {cname or 'a championship without a name'}, not {p.name}")
    store = load_pasted(app)
    ids = store["presets"].setdefault(p.id, [])
    if str(cid) not in ids:
        ids.insert(0, str(cid))
        store["presets"][p.id] = ids[:MAX_PASTED]
    store["names"][str(cid)] = str(cname)
    _save(app, store)
    return {"preset": p.id, "added": str(cname), "season": parsed["season"]}


def set_target(app: App, preset: str, team: str, on: bool) -> dict[str, Any]:
    """Add a team to (or take it off) the preset's want-list targets."""
    p = _preset(app, preset)
    name = (team or "").strip()
    if not name:
        raise ValueError("pick a team")
    cur = _targets(app).get(p.id) or {"teams": [], "maps": [], "per_team_per_map": 5}
    if on:
        return WL.set_targets(app, p.id, teams=[name], add=True)
    left = [t for t in cur["teams"] if not W.same_team(t, name)]
    with catalog.write(app.layout, app.timeout) as con:
        con.execute(
            "INSERT OR REPLACE INTO preset_targets VALUES (?, ?, ?, ?, ?)",
            [p.id, left, cur["maps"], int(cur["per_team_per_map"] or 5), WL._now()],
        )
    return {"preset": p.id, "teams": left, "maps": cur["maps"], "per_team_per_map": cur["per_team_per_map"]}


def to_download(app: App, preset: str, client: FaceitClient | None = None, now: float | None = None) -> dict[str, Any]:
    """For the preset's target teams and maps (want-list targets): their matches this season on those maps that are
    not stored yet, newest first, each with its match room link. The season is the newest one found."""
    p = _preset(app, preset)
    t = _targets(app).get(p.id) or {}
    teams, maps = t.get("teams") or [], set(t.get("maps") or [])
    if not teams or not maps:
        return {"preset": p.id, "season": None, "teams": [], "why": "set target teams and maps first"}
    client = client or F.make_client(app)
    view = division(app, p.id, client=client, now=now)
    if not view["season"]:
        return {"preset": p.id, "season": None, "teams": [], "why": f"no season of {p.name} found on FACEIT yet"}
    matches: list[dict[str, Any]] = []
    for c in view["championships"]:
        try:
            ms, _cut = _matches(client, c["id"])
        except FaceitError:
            continue
        for m in ms:
            m["_stage"] = c["stage"]
        matches += ms
    stored = _stored_ids(app)
    mine, _ = FN.my_competitions(app)  # my team's FACEIT team ids: a match against us is never a benchmark demo
    out = []
    for name in teams:
        hits = [r for r in view["teams"] if W.same_team(str(r["name"] or ""), name)]
        if not hits:
            out.append({"team": name, "found": False, "matches": []})
            continue
        tv = _team_view(client, matches, hits[0], stored)
        rows = [
            m
            for m in tv["matches"]
            if not m["stored_match"]
            and m["demo"]
            and str(m.get("opponent_id") or "") not in mine
            and any(x["map"] in maps for x in m["maps"])
        ]
        out.append({"team": hits[0]["name"], "found": True, "matches": rows})
    return {"preset": p.id, "season": view["season"], "teams": out, "source": SOURCE}
