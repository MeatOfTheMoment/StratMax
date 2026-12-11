"""The app's Overview page (Phase 12b, D-111): my team at a glance, alerts, and the latest official match.

Everything comes from the stored matches and the same services the reports use, so every number carries its rounds
and confidence. Notes are never read here.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from stratmax.services.analysis import Analysis, AnalysisError, Query
from stratmax.services.core import App
from stratmax.storage import catalog
from stratmax.version import INGEST_SCHEMA_VERSION

log = logging.getLogger("stratmax.overview")
FORM_MATCHES = 10
THIN_MATCHES = 3  # fewer of your matches than this on a pool map: an alert
_latest_cache: dict[tuple[str, str], dict[str, Any]] = {}


def _rounds(score: str) -> tuple[int, int]:
    a, _, b = score.partition("-")
    try:
        return int(a), int(b)
    except ValueError:
        return 0, 0


def _alert(level: str, text: str, link: str | None = None, action: str | None = None) -> dict[str, Any]:
    return {"level": level, "text": text, "link": link, "action": action}


def _ref(p: dict[str, Any]) -> str:
    """'ESEA Main NA (your current division)'; tier 1 is just 'the tier 1 benchmark'."""
    if p["your_reference"] == "tier 1":
        return "the tier 1 benchmark"
    return f"{p['name']} (your {p['your_reference']})"


def _safe(what: str, fn, default=None):
    try:
        return fn()
    except (AnalysisError, ValueError, OSError) as exc:
        log.info("overview: %s unavailable: %s", what, exc)
        return default


def competitions(app: App) -> dict[str, str]:
    """match_id -> the FACEIT competition name of every stored match linked to FACEIT."""
    from stratmax.services import faceit as F

    F.ensure_schema(app)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT match_id, competition_name FROM faceit_matches WHERE competition_name IS NOT NULL"
        ).fetchall()
    return {str(mid): str(name) for mid, name in rows}


def season_record(mine: list[dict[str, Any]], comps: dict[str, str], want: int | str | None = None) -> dict[str, Any]:
    """Pure: the record of my official matches in one season (D-142, D-145).

    The season is read from the FACEIT competition name ('S59 NA Main B - Regular Season'), and the current season is
    the newest one among my official matches; regular season and playoffs both count. `want`: None = the current
    season, a number = that season, "all" = every official match (`season` None). Without any official match linked
    to an ESEA season, every official match counts and `season` is None. `mine` is newest first.
    """
    from stratmax.services.faceit_div import read_name

    off = [m for m in mine if m["match_type"] == "official"]
    parsed = {m["match_id"]: read_name(comps.get(m["match_id"])) for m in off}
    seasons = sorted({p["season"] for p in parsed.values() if p}, reverse=True)
    current = seasons[0] if seasons else None
    pick = None if want == "all" else (want if want in seasons else current)
    rows = [m for m in off if pick is None or (parsed[m["match_id"]] or {}).get("season") == pick]
    by_stage: dict[str, dict[str, int]] = {}
    for m in rows:
        p = parsed[m["match_id"]]
        st = by_stage.setdefault(p["stage"] if p else "unknown", {"matches": 0, "won": 0})
        st["matches"] += 1
        st["won"] += m["won"]
    won = sum(m["won"] for m in rows)
    names = sorted({comps[m["match_id"]] for m in rows if m["match_id"] in comps})
    return {
        "season": pick,
        "current": current,
        "seasons": seasons,
        "matches": rows,
        "played": len(rows),
        "won": won,
        "lost": len(rows) - won,
        "by_stage": by_stage,
        "competitions": names,
        "official_not_in_season": len(off) - len(rows),
    }


def _map_rows(matches: list[dict[str, Any]], pool: list[str], lv) -> list[dict[str, Any]]:
    """Pure: per map played (and every pool map): matches, wins and round win % from the scoreboards."""
    maps: dict[str, dict[str, Any]] = {}
    for m in matches:
        r = maps.setdefault(m["map"], {"map": m["map"], "matches": 0, "won": 0, "rounds_won": 0, "rounds_lost": 0})
        us, them = _rounds(m["score"])
        r["matches"] += 1
        r["won"] += m["won"]
        r["rounds_won"] += us
        r["rounds_lost"] += them
    for mp in pool:
        maps.setdefault(mp, {"map": mp, "matches": 0, "won": 0, "rounds_won": 0, "rounds_lost": 0})
    map_rows = []
    for mp, r in maps.items():
        n = r["rounds_won"] + r["rounds_lost"]
        map_rows.append(
            {
                **r,
                "in_pool": mp in pool,
                "pool_rank": pool.index(mp) + 1 if mp in pool else None,
                "round_win_pct": round(r["rounds_won"] / n * 100, 1) if n else None,
                "rounds": n,
                "confidence": lv(n),
            }
        )
    map_rows.sort(key=lambda r: (r["pool_rank"] or 99, -r["matches"]))
    return map_rows


def read_view(season: str | None) -> int | str | None:
    """Pure: the Overview's ?season= value: "all", a season number, or None (the current season)."""
    s = (season or "").strip().lower()
    if s in ("", "current"):
        return None
    if s == "all":
        return "all"
    s = s.removeprefix("s")
    if s.isdigit():
        return int(s)
    raise AnalysisError(f"season must be all, current or a season number, not {season!r}")


def overview(app: App, season: str | None = None) -> dict[str, Any]:
    from stratmax.services.myteam import MyTeamView, get_roster, my_matches
    from stratmax.services.teams import team_profile

    want = read_view(season)

    a = Analysis(app)
    lv = a.cfg.confidence.rounds.level
    try:
        roster = get_roster(app)
    except AnalysisError as exc:
        return {"setup_needed": str(exc), "alerts": [_alert("warn", str(exc), "/setup")]}
    team = roster["team"]
    mine = my_matches(app, Query(scope="all"))["matches"]
    pool = team["map_pool"] or []

    # record, form and maps from the scoreboard of every recognised match
    record = {"matches": len(mine), "won": sum(m["won"] for m in mine), "by_type": {}}
    record["lost"] = record["matches"] - record["won"]
    for m in mine:
        t = record["by_type"].setdefault(m["match_type"] or "unknown", {"matches": 0, "won": 0})
        t["matches"] += 1
        t["won"] += m["won"]
    # the Record card: official matches of one season (D-142), or every official match (All time, D-145)
    season = season_record(mine, _safe("competitions", lambda: competitions(app), {}), want)
    record["season"] = {k: v for k, v in season.items() if k != "matches"}
    all_time = want == "all" or season["season"] is None
    # the other cards: every stored match of my team (All time), or the official matches of that season
    counted = mine if all_time else season["matches"]
    form = [
        {
            "match_id": m["match_id"],
            "map": m["map"],
            "opponent": m["opponent"],
            "score": m["score"],
            "won": m["won"],
            "type": m["match_type"],
            "played_at": m["played_at"],
        }
        for m in season["matches"][:FORM_MATCHES]
    ]
    map_rows = _map_rows(counted, pool, lv)

    q = Query() if all_time else Query(match_ids=tuple(m["match_id"] for m in counted))
    prof = _safe("team profile", lambda: team_profile(app, "my team", q, lineup="all")) if all_time or counted else None
    stats = None
    if prof:
        stats = {
            "rounds": prof["rounds"],
            "by_side": prof["by_side"],
            "by_buy_type": prof["by_buy_type"],
            "totals": prof["team_totals"],
            "players": prof["players"],
            "sample": {k: v for k, v in prof["sample"].items() if k != "match_ids"},
            "scope": prof["scope"],
        }

    out = {
        "team": team,
        "roster": [r for r in roster["roster"] if r["status"] in ("active", "stand-in", "trial")],
        "record": record,
        "form": form,
        "maps": map_rows,
        "stats": stats,
        "latest_official": _safe("latest official match", lambda: latest_official(app, mine)),
        "alerts": alerts(app, team, mine, map_rows if all_time else _map_rows(mine, pool, lv)),
        "view": {
            "all_time": all_time,
            "season": None if all_time else season["season"],
            "current": season["current"],
            "seasons": season["seasons"],
            "matches": len(counted),
        },
        "notes": [
            (
                "All time: maps and stats count every stored match recognised as your team (all match types); the "
                "record counts official matches; benchmark matches never count"
                if all_time
                else f"season {season['season']}: every card counts your official matches of ESEA season "
                f"{season['season']} only (regular season and playoffs), {len(counted)} matches"
            ),
        ],
    }
    view = MyTeamView(app)
    out["team"]["recognised_by"] = f"at least {view.config.recognition.min_roster_players} roster players on a side"
    return out


def latest_official(app: App, mine: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A breakdown of the newest official match of my team: score by half and side, players, flagged moments."""
    from stratmax.services.core import match_detail
    from stratmax.services.mistakes import mistake_log
    from stratmax.services.teams import team_profile

    off = [m for m in mine if m["match_type"] == "official"]
    if not off:
        return None
    m = off[0]
    key = (m["match_id"], str(INGEST_SCHEMA_VERSION))
    if key in _latest_cache:
        return _latest_cache[key]
    detail = match_detail(app, m["match_id"])
    prof = team_profile(app, "my team", Query(match=m["match_id"], scope="all"), lineup="all")
    log_ = _safe(
        "mistake log",
        lambda: mistake_log(app, "my team", Query(match=m["match_id"], map_name=m["map"], scope="all"), limit=500),
    )
    with catalog.read(app.layout, app.timeout) as con:
        rounds = con.execute(
            "SELECT round_num, winner_team_key, winner_side, reason FROM rounds WHERE match_id = ? "
            "AND NOT coalesce(is_knife, false) ORDER BY round_num",
            [m["match_id"]],
        ).fetchall()
    ours_key = "A" if detail["match"].get("team_a_name") == m["our_name_in_demo"] else "B"
    strip = [{"round": rn, "won": wk == ours_key, "side_won": ws, "reason": reason} for rn, wk, ws, reason in rounds]
    res = {
        "match_id": m["match_id"],
        "map": m["map"],
        "opponent": m["opponent"],
        "score": m["score"],
        "won": m["won"],
        "played_at": m["played_at"],
        "stand_ins": m["stand_ins"],
        "rounds": strip,
        "by_side": prof["by_side"],
        "by_buy_type": prof["by_buy_type"],
        "totals": prof["team_totals"],
        "players": prof["players"],
        "flagged": ({"total": log_["total"], "by_type": log_["counts"], "types": log_["types"]} if log_ else None),
        "links": {
            "replay": f"/replay?match={m['match_id']}",
            "heatmap": f"/maps?map={m['map']}&match={m['match_id']}&kind=deaths&mode=heatmap",
        },
    }
    _latest_cache.clear()
    _latest_cache[key] = res
    return res


def alerts(app: App, team: dict[str, Any], mine: list[dict[str, Any]], maps: list[dict[str, Any]]) -> list[dict]:
    """Things that need the owner: thin or missing benchmarks and maps, waiting demos, stored data to update."""
    from stratmax.maps.zones import load_zone_map
    from stratmax.services.benchmarks import list_presets
    from stratmax.services.core import inbox_folders
    from stratmax.services.wantlist import want_list

    out: list[dict[str, Any]] = []
    pool = team["map_pool"] or []
    # benchmarks: the three references and the want-lists
    presets = _safe("presets", lambda: list_presets(app)["presets"], [])
    for p in presets:
        if not p["your_reference"]:
            continue
        if p["matches_counted"] == 0:
            out.append(
                _alert(
                    "warn",
                    f"No benchmark demos for {_ref(p)}: grades against it are missing.",
                    "/benchmarks",
                    "See what to download",
                )
            )
            continue
        thin = [mp.replace("de_", "").title() for mp in pool if p["by_map"].get(mp, 0) < THIN_MATCHES]
        if thin:
            out.append(
                _alert(
                    "warn",
                    f"{_ref(p)[0].upper() + _ref(p)[1:]} has fewer than {THIN_MATCHES} demos on "
                    f"{', '.join(thin)}: grades there are thin or missing.",
                    "/benchmarks",
                    "See what to download",
                )
            )
    wl = _safe("want-list", lambda: want_list(app)["want_lists"], [])
    for w in wl:
        if w["missing_maps"]:
            teams = ", ".join(w["targets"]["teams"]) if w["targets"].get("teams") else "the target teams"
            out.append(
                _alert(
                    "info",
                    f"{w['name']}: {w['missing_maps']} maps of {teams} still to download for the want-list.",
                    "/benchmarks",
                    "Want-list",
                )
            )
    # your own maps
    by_map = {r["map"]: r for r in maps}
    for mp in pool:
        n = by_map.get(mp, {}).get("matches", 0)
        if n < THIN_MATCHES:
            out.append(
                _alert(
                    "warn",
                    f"Only {n} of your matches on {mp.replace('de_', '').title()} (map pool #{pool.index(mp) + 1}): "
                    "reports for it rest on very few rounds.",
                    "/demos?o=add",
                    "Add demos",
                )
            )
    root = app.settings.mapdata_dir
    no_zones = [mp.replace("de_", "").title() for mp in pool if not load_zone_map(root, mp).has_file]
    if no_zones:
        out.append(
            _alert(
                "info",
                f"No zone file yet for {', '.join(no_zones)}: the game's own place names are used as areas.",
                "/editor",
                "Map editor",
            )
        )
    # stored data
    with catalog.read(app.layout, app.timeout) as con:
        untyped = con.execute(
            "SELECT count(*) FROM matches WHERE coalesce(match_type, 'unknown') = 'unknown'"
        ).fetchone()[0]
        old = con.execute(
            "SELECT count(*) FROM matches WHERE coalesce(ingest_schema_version, 0) < ?", [INGEST_SCHEMA_VERSION]
        ).fetchone()[0]
        no_loadouts = con.execute(
            "SELECT count(*) FROM matches m WHERE NOT EXISTS (SELECT 1 FROM match_artifacts a "
            "WHERE a.match_id = m.match_id AND a.table_name = 'inventory')"
        ).fetchone()[0]
        seen = {r[0] for r in con.execute("SELECT path FROM inbox_seen").fetchall()}
    if untyped:
        out.append(
            _alert(
                "info",
                f"{untyped} stored matches have no match type (official, scrim, ...).",
                "/demos?o=types",
                "Set match types",
            )
        )
    if old:
        out.append(
            _alert(
                "warn",
                f"{old} stored matches were read by an older StratMax and should be rebuilt "
                "(`stratmax reingest --outdated`).",
                "/setup?o=doctor",
                "Check the setup",
            )
        )
    if no_loadouts:
        out.append(
            _alert(
                "info",
                f"{no_loadouts} stored matches have no loadouts yet (`stratmax add-loadouts`).",
                "/setup?o=doctor",
                "Check the setup",
            )
        )
    folders = _safe("inbox", lambda: inbox_folders(app)["folders"], [])
    from stratmax.ingest.paths import is_candidate

    new_files = 0
    for f in folders:
        p = Path(f["path"])
        if p.is_dir():
            new_files += sum(1 for x in p.iterdir() if x.is_file() and is_candidate(x) and str(x) not in seen)
        if not f["exists"]:
            out.append(_alert("warn", f"The inbox folder {f['path']} does not exist.", "/setup?o=inbox", "Inbox"))
    if new_files:
        a = _alert(
            "warn", f"{new_files} new demo files are waiting in the inbox.", "/demos?o=inbox_once", "Import them"
        )
        a["inbox_new"] = new_files  # the Overview's "what's new" shows it with an import button
        out.append(a)
    # no own matches, no team, no players: the Next step card on top of the Overview says so (D-131)
    order = {"setup": -1, "warn": 0, "info": 1}
    out.sort(key=lambda x: order.get(x["level"], 2))
    return out


def first_run(app: App) -> list[dict[str, Any]]:
    """A new installed copy: lead the user to set up their team first (12c, D-117). Since D-131 the Overview's Next
    step card does this (services/setup_steps.py); kept for `setup_needed` callers and tests."""
    from stratmax.services.myteam import MyTeamView

    out = []
    s = app.settings
    shipped = s.project_root / "config" / "my_team.yaml"
    mine = s.config_dir / "my_team.yaml"
    if s.installed and shipped.is_file() and mine.is_file() and mine.read_bytes() == shipped.read_bytes():
        out.append(
            _alert(
                "setup",
                "Welcome to StratMax. Start by telling it about your team: its name, divisions and map pool.",
                "/setup?o=team",
                "Set up your team",
            )
        )
    try:
        active = MyTeamView(app).current_actives()
    except AnalysisError:
        active = []
    if not active:
        out.append(
            _alert(
                "setup",
                "StratMax doesn't know your players yet: add them (by Steam id or name) so it can find your team "
                "in every demo.",
                "/teams?o=roster",
                "Add your players",
            )
        )
    return out


__all__ = ["alerts", "first_run", "latest_official", "overview"]
