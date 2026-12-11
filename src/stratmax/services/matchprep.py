"""Match prep and veto walkthrough (Phase 14, D-143): The Ops > a team > Prep, the Overview's Next match card, MCP.

Both teams' map pools side by side: our stored demos (never benchmark demos), the opponent's stored demos (with a
scouted team's benchmark demos, D-132) and their FACEIT map records, labelled "from FACEIT, scoreboard only" and never
mixed into the demo numbers. The walkthrough suggests our bans and picks; FACEIT gives no ban order (D-121), so their
steps get only a hint from their own map records and stay "assumed" until the user sets what they did.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import polars as pl

from stratmax.analytics import veto as V
from stratmax.services.analysis import Analysis, AnalysisError, Query
from stratmax.services.core import App
from stratmax.settings.analysis import load_veto

log = logging.getLogger("stratmax.services")
KEYS = ["match_id", "round_num"]
FORMATS = ("bo1", "bo3")
FIRSTS = ("us", "them")
SOURCE = "from FACEIT, scoreboard only"
CACHE_S = 300
_cache: dict[tuple, tuple[float, Any]] = {}


def _cached(key: tuple, fn):
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    val = fn()
    _cache[key] = (time.monotonic(), val)
    return val


def side_rounds(tr: pl.DataFrame) -> dict[str, dict[str, Any]]:
    """Pure: per map, rounds and rounds won, and per side. tr: match_id, round_num, map_name, side, won."""
    out: dict[str, dict[str, Any]] = {}
    for (mp,), g in tr.group_by(["map_name"], maintain_order=True):
        row: dict[str, Any] = {"rounds": g.height, "won": int(g["won"].sum())}
        for side in ("CT", "T"):
            s = g.filter(pl.col("side") == side)
            row[side] = {"rounds": s.height, "won": int(s["won"].sum())}
        out[str(mp)] = row
    return out


def match_records(matches: pl.DataFrame, pairs: pl.DataFrame) -> dict[str, dict[str, int]]:
    """Pure: per map, matches played and won from the final score (a draw counts as played)."""
    sides = dict(pairs.select("match_id", "team_key").iter_rows())
    out: dict[str, dict[str, int]] = {}
    for m in matches.to_dicts():
        key = sides.get(m["match_id"])
        if key is None:
            continue
        us, them = (m["score_a"], m["score_b"]) if key == "A" else (m["score_b"], m["score_a"])
        r = out.setdefault(m["map_name"], {"matches": 0, "matches_won": 0})
        r["matches"] += 1
        r["matches_won"] += int((us or 0) > (them or 0))
    return out


def team_maps(app: App, team: str, current_lineup: bool) -> dict[str, Any]:
    """A team's per-map numbers from its stored demos (default scope: benchmark demos only for a scouted opponent)."""
    from stratmax.services.myteam import MyTeamView
    from stratmax.services.teams import _lineup_rounds, _team_frames

    a = Analysis(app)
    name, pairs, fr = _team_frames(a, team, Query(), ())
    rounds = fr.rounds.filter(~pl.col("is_knife").fill_null(False)).select(KEYS)
    tr = (
        fr.team_rounds.join(pairs, on=["match_id", "team_key"])
        .join(rounds, on=KEYS)
        .join(fr.matches.select("match_id", "map_name"), on="match_id")
        .select(*KEYS, "map_name", "side", pl.col("won").fill_null(False))
    )
    every = side_rounds(tr)
    current: dict[str, dict[str, Any]] = {}
    mine = MyTeamView(app).is_my_team(team)
    if mine and current_lineup:
        keep, _how = _lineup_rounds(a, fr, pairs, "current")
        if keep is not None:
            current = side_rounds(tr.join(keep, on=KEYS))
    return {
        "name": name,
        "mine": mine,
        "every": every,
        "current": current,
        "records": match_records(fr.matches, pairs),
        "matches": pairs["match_id"].n_unique(),
        "rounds": tr.height,
        "notes": list(a.scout_notes),
    }


def _faceit(app: App, name: str, fid: str | None) -> dict[str, Any]:
    from stratmax.faceit.client import FaceitError
    from stratmax.services import faceit as FA
    from stratmax.services import faceit_scout as FS

    if not FA.api_key():
        return {"found": False, "why": "no FACEIT key (Settings > Connections)"}
    try:
        return FS.team_scout(app, name, team_id=fid)
    except FaceitError as exc:
        return {"found": False, "why": str(exc)}
    except Exception:
        log.exception("match prep: FACEIT scouting failed")
        return {"found": False, "why": "FACEIT could not be reached"}


def _data(app: App, opponent: str, fid: str | None) -> dict[str, Any]:
    from stratmax.services.myteam import MyTeamView

    notes: list[str] = []
    us = them = None
    try:
        us = team_maps(app, "my team", current_lineup=True)
    except AnalysisError as exc:
        notes.append(f"our stored demos: {exc}")
    try:
        them = team_maps(app, opponent, current_lineup=False)
    except AnalysisError as exc:
        notes.append(f"{opponent}'s stored demos: {exc}")
    fc = _faceit(app, them["name"] if them else opponent, fid)
    if not (fc.get("found") or them):
        raise AnalysisError(f"nothing is known about {opponent}: no stored demos and nothing from FACEIT ({fc['why']})")
    cfg = load_veto(app.settings.config_dir)
    team_pool = list(MyTeamView(app).config.team.map_pool or [])
    if fc.get("found") and (fp := fc.get("map_pool")):
        pool = list(fp["maps"])
        pool_source = f"FACEIT: the pool of {fc['team']['name']}'s latest league match ({fp.get('competition') or '?'})"
    else:
        pool = list(cfg.default_pool)
        pool_source = f"config/veto.yaml (checked {cfg.pool_checked or 'by hand'})"
    return {
        "us": us,
        "them": them,
        "faceit": fc,
        "pool": pool,
        "pool_source": pool_source,
        "team_pool": team_pool,
        "notes": notes,
    }


def _rows(d: dict[str, Any], few: int, level) -> list[dict[str, Any]]:
    us, them, fc = d["us"], d["them"], d["faceit"]
    life = {r["map"]: r for r in fc.get("maps_lifetime") or []} if fc.get("found") else {}
    recent = {r["map"]: r for r in fc.get("maps_recent") or []} if fc.get("found") else {}
    team_pool = d["team_pool"]
    ordered = [m for m in team_pool if m in d["pool"]] + [m for m in d["pool"] if m not in team_pool]
    rows = []
    for mp in ordered:
        ours: dict[str, Any] = {"rounds": 0, "won": 0}
        if us:
            cur, every = us["current"].get(mp), us["every"].get(mp)
            if cur and cur["rounds"] >= few:
                ours = {**cur, "lineup": "today's lineup"}
            elif every:
                ours = {**every, "lineup": "every lineup" if us["current"] else None}
            ours.update(us["records"].get(mp, {"matches": 0, "matches_won": 0}))
            ours["all_lineups_rounds"] = (every or {}).get("rounds", 0)
        ours["confidence"] = level(ours["rounds"])
        td: dict[str, Any] = {"rounds": 0, "won": 0}
        if them and (t := them["every"].get(mp)):
            td = {**t, **them["records"].get(mp, {"matches": 0, "matches_won": 0})}
        td["confidence"] = level(td["rounds"])
        lf, rc = life.get(mp), recent.get(mp)
        rows.append(
            {
                "map": mp,
                "pool_rank": team_pool.index(mp) + 1 if mp in team_pool else None,
                "us": ours,
                "them_demo": td,
                "them_faceit": {"played": lf["played"], "won": lf["won"]} if lf else None,
                "them_recent": {"played": rc["played"], "won": rc["won"]} if rc else None,
            }
        )
    return rows


def match_prep(
    app: App,
    opponent: str,
    best_of: str = "bo3",
    first: str = "us",
    steps: list[str | None] | None = None,
    faceit_team_id: str | None = None,
) -> dict[str, Any]:
    """Both teams' maps side by side and the veto walkthrough. `steps` overrides the walkthrough step by step."""
    opponent = " ".join(str(opponent or "").split())[:100]
    if not opponent:
        raise AnalysisError("name the opponent")
    fmt_name = str(best_of or "bo3").lower().replace("best of ", "bo").replace(" ", "")
    if fmt_name in ("1", "3"):
        fmt_name = f"bo{fmt_name}"
    if fmt_name not in FORMATS:
        raise AnalysisError(f"best_of must be one of {', '.join(FORMATS)}")
    if first not in FIRSTS:
        raise AnalysisError("first must be 'us' or 'them' (who bans first)")
    cfg = load_veto(app.settings.config_dir)
    a = Analysis(app)
    conf = a.cfg.confidence.rounds
    db = app.layout.catalog
    stamp = db.stat().st_mtime if db.exists() else 0  # a new import or a changed tag starts over
    fid = (faceit_team_id or "").strip()[:40] or None
    d = _cached((opponent.lower(), fid, stamp), lambda: _data(app, opponent, fid))
    rows = _rows(d, conf.insufficient_below, conf.level)
    if len(rows) < 2:
        raise AnalysisError("the map pool has fewer than two maps")
    norm = [(norm_map_name(x) if x else None) for x in (steps or [])]
    res = V.walk(rows, cfg.formats[fmt_name], first, norm, cfg)
    for r in rows:
        r["edge"] = res["edges"][r["map"]]
        r["side_choice"] = V.side_choice(r, cfg)
    them, fc = d["them"], d["faceit"]
    name = them["name"] if them else (fc.get("team") or {}).get("name") or opponent
    us = d["us"]
    return {
        "opponent": name,
        "us": app_team_name(app),
        "format": fmt_name,
        "first": first,
        "pool": {"maps": [r["map"] for r in rows], "source": d["pool_source"], "our_order": d["team_pool"]},
        "maps": rows,
        "veto": {k: v for k, v in res.items() if k != "edges"},
        "sample": {
            "us": {"matches": us["matches"], "rounds": us["rounds"], "confidence": conf.level(us["rounds"])}
            if us
            else None,
            "them": {"matches": them["matches"], "rounds": them["rounds"], "confidence": conf.level(them["rounds"])}
            if them
            else None,
        },
        "faceit": {
            "found": bool(fc.get("found")),
            "why": fc.get("why"),
            "team": fc.get("team"),
            "record": fc.get("record"),
            "source": SOURCE,
            "faceit_team_id": fid,
        },
        "notes": [
            *d["notes"],
            *(them["notes"] if them else []),
            "our numbers: our stored demos, never benchmark demos; today's lineup (all five on our side are active "
            f"players) when it has {conf.insufficient_below}+ rounds on a map, otherwise every lineup",
            "their demo numbers: demos with them in it (benchmark demos only when a preset scouts them)",
            f"their FACEIT numbers are {SOURCE}: maps they ended up playing, never mixed into the demo numbers",
            "FACEIT gives no pick and ban order: their steps are hints from their map records only, not predictions",
            "the edge is our round share above 50 % minus theirs (thin samples pulled towards 50 %), plus a small "
            "bonus for our pool order and a penalty for maps we've hardly played (config/veto.yaml): a guide, not a "
            "forecast",
        ],
    }


def norm_map_name(name: str) -> str:
    s = str(name).strip().lower()
    return s if s.startswith("de_") else f"de_{s}"


def app_team_name(app: App) -> str:
    from stratmax.services.myteam import MyTeamView

    return MyTeamView(app).config.team.name or "my team"


# --- the printable version ----------------------------------------------------------------------------------------
def _map(m: str) -> str:
    return m.replace("de_", "").title()


def _rec(won: int, n: int) -> str:
    return f"{won / n * 100:.0f}% ({n})" if n else "-"


def markdown(p: dict[str, Any]) -> str:
    """The prep as Markdown for `make_document` (pure)."""
    us, them = p["us"], p["opponent"]
    out = [
        f"**{us} vs {them}**, {p['format'].upper()}, {'we' if p['first'] == 'us' else them} ban first.",
        f"Map pool: {', '.join(_map(m) for m in p['pool']['maps'])} ({p['pool']['source']}).",
        "",
        "## Veto",
        "",
        "| Step | Team | Action | Map | Why |",
        "|---|---|---|---|---|",
    ]
    for s in p["veto"]["steps"]:
        who = us if s["actor"] == "us" else them
        how = "set by you" if s["set_by_user"] else ("assumed" if s["assumed"] else "suggested")
        why = s["suggestion"]["reason"] if s["map"] == s["suggestion"]["map"] else "set by you"
        out.append(f"| {s['step']} | {who} | {s['action']} ({how}) | {_map(s['map'])} | {why} |")
    if p["veto"]["left"]:
        word = "Decider" if p["format"] == "bo3" else "Map played"
        out.append(f"| | | {word} | {_map(p['veto']['left'])} | the map left |")
    out += ["", "## Maps side by side", ""]
    out += [
        f"| Map | Pool | {us} maps | {us} rounds won | CT / T | {them} maps | {them} rounds won | CT / T | "
        f"{them} on FACEIT (lifetime) | Edge |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in p["maps"]:
        u, t, f = r["us"], r["them_demo"], r["them_faceit"]

        def sides(x: dict[str, Any]) -> str:
            ct, tt = x.get("CT") or {}, x.get("T") or {}
            if not (ct.get("rounds") or tt.get("rounds")):
                return "-"
            pc = lambda s: f"{s['won'] / s['rounds'] * 100:.0f}" if s.get("rounds") else "-"  # noqa: E731
            return f"{pc(ct)} / {pc(tt)} %"

        def maps(x: dict[str, Any]) -> str:
            n = x.get("matches", 0)
            return f"{x.get('matches_won', 0)}-{n - x.get('matches_won', 0)}" if n else "-"

        out.append(
            f"| {_map(r['map'])} | {r['pool_rank'] or '-'} | {maps(u)} | {_rec(u['won'], u['rounds'])} | {sides(u)} | "
            f"{maps(t)} | {_rec(t['won'], t['rounds'])} | {sides(t)} | "
            f"{(str(f['won']) + '-' + str(f['played'] - f['won'])) if f else '-'} | {r['edge']['score']:+.1f} |"
        )
    out.append("")
    out.append(f"FACEIT numbers are {SOURCE}. Rounds won: today's lineup when it has enough rounds, else every lineup.")
    played = [r for r in p["maps"] if r["map"] in p["veto"]["played"]]
    if played:
        out += ["", "## Maps to prepare", ""]
        for r in sorted(played, key=lambda r: p["veto"]["played"].index(r["map"])):
            out.append(f"### {_map(r['map'])}")
            out.append("")
            out.append("- " + "; ".join(r["edge"]["reasons"]) + f" (edge {r['edge']['score']:+.1f})")
            sc = r.get("side_choice")
            if sc:
                ct, tt = sc["by_side"]["CT"], sc["by_side"]["T"]
                none = "" if ct["n_theirs"] or tt["n_theirs"] else " (no side rounds of theirs: ours only)"
                out.append(
                    f"- if we choose the side: start {sc['start']}{' (close)' if sc['close'] else ''}{none}; our CT "
                    f"against their T {ct['edge']:+.1f} (n={ct['n_ours']}/{ct['n_theirs']}), our T against their CT "
                    f"{tt['edge']:+.1f} (n={tt['n_ours']}/{tt['n_theirs']})"
                )
            out.append("")
    sm = p["sample"]
    out += ["## Sample and sources", ""]
    if sm["us"]:
        out.append(f"- {us}: {sm['us']['matches']} matches, {sm['us']['rounds']} rounds ({sm['us']['confidence']})")
    if sm["them"]:
        out.append(
            f"- {them}: {sm['them']['matches']} matches, {sm['them']['rounds']} rounds ({sm['them']['confidence']})"
        )
    out += [f"- {n}" for n in p["notes"]]
    return "\n".join(out)


def save_pdf(app: App, prep: dict[str, Any]) -> dict[str, Any]:
    from stratmax.services.documents import make_document

    title = f"{prep['us']} vs {prep['opponent']} {prep['format'].upper()} match prep"
    return make_document(app, title, markdown(prep))
