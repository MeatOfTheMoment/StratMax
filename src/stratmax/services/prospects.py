"""Watchlist of players the owner is considering, and their shared history with the team (Phase 7a, D-098).

A watched player is found by steamid in every stored match. Watching tags nothing: which matches count is decided when
asked, so benchmark data never moves into team or opponent profiles. Only new imports in which a watched player plays on
the owner's team get the `trial` tag (D-100).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import polars as pl

from stratmax.analytics import shared as SH
from stratmax.queries.load import MatchFilter, load_frames, norm_map, select_matches
from stratmax.roster import recognition as R
from stratmax.services.analysis import Analysis, AnalysisError
from stratmax.services.core import App
from stratmax.services.myteam import MyTeamView
from stratmax.settings.team import ROLES
from stratmax.storage import catalog
from stratmax.version import CATALOG_SCHEMA_VERSION

MAX_TEXT = 300
OURS = ("active", "benched")  # already the owner's players: not prospects
CONTEXTS = ("with_us", "against_us", "elsewhere", "benchmark")
NOTE_RULE = "reason and slot are for gameplay only; never health, personal or private information about a prospect"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _ready(app: App) -> None:
    with catalog.read(app.layout, app.timeout) as con:
        v = con.execute("SELECT value FROM schema_meta WHERE key = 'catalog_schema_version'").fetchone()
    if v is None or int(v[0]) < CATALOG_SCHEMA_VERSION:
        catalog.migrate(app.layout, app.timeout)


def _status(app: App) -> dict[int, tuple[str, str | None, str | None]]:
    st = R.status_at(MyTeamView(app).entries(), date.today())
    return {int(r["steamid"]): (r["status"], r["name"], r["role"]) for r in st.to_dicts()}


def _text(value: str | None, what: str) -> str | None:
    v = (value or "").strip()
    if len(v) > MAX_TEXT:
        raise AnalysisError(f"{what} is too long (at most {MAX_TEXT} characters)")
    return v or None


def watched(app: App) -> dict[int, dict[str, Any]]:
    """steamid -> entry: the watchlist, plus roster entries whose status today is prospect."""
    _ready(app)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT steamid, name, reason, role, slot, added_at FROM prospects "
            "WHERE removed_at IS NULL ORDER BY added_at"
        ).fetchall()
    out = {
        int(s): {
            "name": n,
            "reason": why,
            "role": role,
            "slot": slot,
            "added": at.date().isoformat(),
            "from": "watchlist",
        }
        for s, n, why, role, slot, at in rows
    }
    for s, (status, name, role) in _status(app).items():
        if status == "prospect" and s not in out:
            out[s] = {"name": name, "reason": None, "role": role, "slot": None, "added": None, "from": "roster"}
    return out


def resolve(app: App, ref: str) -> tuple[int, str | None]:
    """A watched player by name or steamid first, then any player seen in a demo; an unseen steamid is accepted."""
    r = ref.strip()
    names = {s: e["name"] for s, e in watched(app).items()}
    hits = [s for s, n in names.items() if n and n.lower() == r.lower()]
    if len(hits) == 1:
        return hits[0], names[hits[0]]
    try:
        return Analysis(app).resolve_player(r)
    except AnalysisError:
        if r.isdigit() and len(r) == 17:
            return int(r), names.get(int(r))
        raise


def add_prospect(
    app: App,
    player: str,
    reason: str | None = None,
    role: str | None = None,
    slot: str | None = None,
    source: str = "cli",
) -> dict[str, Any]:
    if role and role not in ROLES:
        raise AnalysisError(f"role must be one of {', '.join(ROLES)}, not {role!r}")
    reason, slot = _text(reason, "reason"), _text(slot, "slot")
    sid, name = resolve(app, player)
    status = _status(app).get(sid, (None, None, None))[0]
    if status in OURS:
        raise AnalysisError(f"{name or sid} is on your roster ({status}), so there is nothing to scout")
    _ready(app)
    with catalog.write(app.layout, app.timeout) as con:
        row = con.execute(
            "SELECT prospect_id FROM prospects WHERE steamid = ? AND removed_at IS NULL", [sid]
        ).fetchone()
        if row:
            con.execute(
                "UPDATE prospects SET name = coalesce(?, name), reason = coalesce(?, reason), "
                "role = coalesce(?, role), slot = coalesce(?, slot), updated_at = ? WHERE prospect_id = ?",
                [name, reason, role, slot, _now(), row[0]],
            )
        else:
            con.execute(
                "INSERT INTO prospects (steamid, name, reason, role, slot, source, added_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [sid, name, reason, role, slot, source, _now(), _now()],
            )
    return {
        "action": "updated" if row else "added",
        "player": {"steamid": str(sid), "name": name},
        "seen_in": _summary(appearances(app, [sid])),
        "notes": [NOTE_RULE],
    }


def remove_prospect(app: App, player: str) -> dict[str, Any]:
    sid, name = resolve(app, player)
    with catalog.write(app.layout, app.timeout) as con:
        n = con.execute(
            "UPDATE prospects SET removed_at = ?, updated_at = ? WHERE steamid = ? AND removed_at IS NULL RETURNING 1",
            [_now(), _now(), sid],
        ).fetchall()
    notes = []
    if not n and _status(app).get(sid, (None,))[0] == "prospect":
        notes.append(
            "this player is a prospect on the roster; change that with set_roster_entry / `stratmax roster set`"
        )
    return {"player": {"steamid": str(sid), "name": name}, "removed": bool(n), "notes": notes}


# --- appearances ---------------------------------------------------------------------------------------------------


def appearances(app: App, sids: list[int], match_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Every stored match with one of these players, and in which context: with us, against us, a benchmark demo, or
    elsewhere."""
    if not sids:
        return []
    marks = ", ".join("?" for _ in sids)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT mp.match_id, mp.steamid, mp.team_key, mp.team_name, mp.name, mp.rounds_played, "  # noqa: S608
            "m.map_name, m.played_at, m.match_type, m.team_a_name, m.team_b_name, m.score_a, m.score_b, "
            "EXISTS (SELECT 1 FROM match_scopes s WHERE s.match_id = m.match_id AND s.scope = 'benchmark') "
            f"FROM match_players mp JOIN matches m USING (match_id) WHERE mp.steamid IN ({marks}) "
            "ORDER BY m.played_at DESC NULLS LAST, mp.match_id",
            list(sids),
        ).fetchall()
    if match_ids is not None:
        keep = set(match_ids)
        rows = [r for r in rows if r[0] in keep]
    if not rows:
        return []
    ms = select_matches(app.layout, MatchFilter(scope="all", match_ids=tuple({r[0] for r in rows})), app.timeout)
    ours = dict(MyTeamView(app).pairs(ms).iter_rows())
    out = []
    for mid, sid, tk, team, name, n, mp, at, mt, ta, tb, sa, sb, bench in rows:
        if mid in ours:
            context = "with_us" if ours[mid] == tk else "against_us"
        else:
            context = "benchmark" if bench else "elsewhere"
        out.append(
            {
                "match_id": mid,
                "steamid": str(sid),
                "name_in_demo": name,
                "team": team,
                "context": context,
                "map": mp,
                "played_at": at.isoformat(sep=" ", timespec="minutes") if at else None,
                "match_type": mt,
                "rounds": int(n or 0),
                "result": f"{ta} {sa}-{sb} {tb}",
            }
        )
    return out


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "matches": len(rows),
        "rounds": sum(r["rounds"] for r in rows),
        "by_context": {
            c: {"matches": len(x), "rounds": sum(r["rounds"] for r in x)}
            for c in CONTEXTS
            if (x := [r for r in rows if r["context"] == c])
        },
        "maps": sorted({r["map"] for r in rows}),
        "teams": sorted({r["team"] for r in rows if r["team"]}),
    }


def list_prospects(app: App) -> dict[str, Any]:
    a = Analysis(app)
    w = watched(app)
    status = _status(app)
    rows = appearances(app, list(w))
    items = []
    for sid, e in w.items():
        mine = [r for r in rows if r["steamid"] == str(sid)]
        s = _summary(mine)
        items.append(
            {
                "player": {"steamid": str(sid), "name": e["name"] or (mine[0]["name_in_demo"] if mine else None)},
                **{k: e[k] for k in ("reason", "role", "slot", "added", "from")},
                "roster_status": status.get(sid, (None,))[0],
                **s,
                "confidence": a.cfg.confidence.rounds.level(s["rounds"]),
                "latest": mine[:3],
            }
        )
    return {
        "prospects": items,
        "notes": [
            "context: with_us / against_us = your team played; benchmark = a benchmark demo; elsewhere = other matches",
            "players are found by steamid; names in the demos can differ",
            NOTE_RULE,
        ],
    }


def flag_new(app: App, match_ids: list[str]) -> dict[str, list[str]]:
    """match id -> lines for the import report about watched players in these new matches."""
    w = watched(app)
    words = {"with_us": "with your team", "against_us": "against your team", "benchmark": "in a benchmark demo"}
    out: dict[str, list[str]] = {}
    for r in appearances(app, list(w), match_ids):
        name = w[int(r["steamid"])]["name"] or r["name_in_demo"]
        shown = f" as {r['name_in_demo']}" if r["name_in_demo"] and r["name_in_demo"] != name else ""
        where = words.get(r["context"], "in a match without your team")
        out.setdefault(r["match_id"], []).append(
            f"watchlist: {name}{shown} played for {r['team'] or 'a team'} {where} ({r['rounds']} rounds)"
        )
    return out


def trial_matches(app: App, sid: int) -> list[dict[str, Any]]:
    """Matches the player played with the owner's team that are marked trial (scope tag or match type)."""
    rows = [r for r in appearances(app, [sid]) if r["context"] == "with_us"]
    if not rows:
        return []
    with catalog.read(app.layout, app.timeout) as con:
        tagged = {r[0] for r in con.execute("SELECT match_id FROM match_scopes WHERE scope = 'trial'").fetchall()}
    return [r for r in rows if r["match_id"] in tagged or r["match_type"] == "trial"]


def mark_trials(app: App, match_ids: list[str]) -> list[str]:
    """Tag new matches `trial` when a watched player played on the owner's team (the match type stays). Only for new
    imports: older matches are the owner's to tag."""
    from stratmax.ingest.pipeline import ScopeTag, tag_match

    ids = sorted({r["match_id"] for r in appearances(app, list(watched(app)), match_ids) if r["context"] == "with_us"})
    if ids:
        with catalog.write(app.layout, app.timeout) as con:
            for mid in ids:
                tag_match(con, mid, [ScopeTag("trial")], None, "watchlist")
    return ids


# --- shared history ------------------------------------------------------------------------------------------------


def _rate(n: int, k: int, level) -> dict[str, Any]:
    return {"n": n, "count": k, "share": round(k / n, 3) if n else None, "confidence": level(n)}


def shared_history(app: App, player: str, map_name: str | None = None) -> dict[str, Any]:
    """Rounds in which the player was on the same team as your current players, and how they played together."""
    a = Analysis(app)
    sid, name = resolve(app, player)
    view = MyTeamView(app)
    mates = [m for m in view.current_actives() if m != sid]
    names = {int(s): n for s, n in view.entries().select("steamid", "name").iter_rows()}
    if sid in view.current_actives():
        raise AnalysisError(f"{name or sid} is one of your current players; use compare_lineups instead")
    mine = appearances(app, [sid])
    if map_name:
        mine = [r for r in mine if r["map"] == norm_map(map_name)]
    marks = ", ".join("?" for _ in mates)
    ids: list[str] = []
    if mine and mates:
        with catalog.read(app.layout, app.timeout) as con:
            got = con.execute(
                f"SELECT DISTINCT match_id, team_key FROM match_players WHERE steamid IN ({marks}) "  # noqa: S608
                "INTERSECT SELECT match_id, team_key FROM match_players WHERE steamid = ?",
                [*mates, sid],
            ).fetchall()
        together = {r[0] for r in got}
        ids = [r["match_id"] for r in mine if r["match_id"] in together]
    cfg, conf = a.cfg.shared_history, a.cfg.confidence
    body: dict[str, Any] = {
        "player": {"steamid": str(sid), "name": name},
        "map": norm_map(map_name) if map_name else None,
        "matches": [r for r in mine if r["match_id"] in set(ids)],
        "teammates": [],
    }
    notes = [
        "only rounds in which both were on the same team; everything is an observation with its n, not a cause",
        f"a trade = the killer was killed by the other within {cfg.trade_window_s:g} s; only deaths while the other "
        "was alive count. Every avenged death counts, so don't compare with 'deaths traded %' in the stats, where one "
        "kill trades only the earliest death",
        f"trade range = {a.cfg.duels.trade_range:g} units (line of sight is not checked here)",
        "without these matches nothing can be said about how they play together: that needs a trial",
    ]
    rounds_total = 0
    if ids:
        ms = select_matches(app.layout, MatchFilter(scope="all", match_ids=tuple(ids)), app.timeout)
        fr = load_frames(app.layout, ms, ("kills", "blinds", "positions"), app.timeout)
        sr = SH.shared_rounds(fr.player_rounds, sid, mates)
        rounds_total = sr.select(SH.KEYS).unique().height
        kills, blinds = fr.tables["kills"], fr.tables["blinds"]
        tr = SH.trades(kills, sr, sid, fr.tick_rates, cfg.trade_window_s)
        fl = SH.flash_help(kills, blinds, sr, sid, fr.tick_rates)
        tf = SH.team_flashes(blinds, sr, sid, cfg.team_flash_min_s)
        sp = SH.spacing(fr.tables["positions"], sr, sid, fr.rounds, a.cfg.duels.trade_range)
        res = SH.round_results(sr, fr.rounds)
        ev, rl = conf.events.level, conf.rounds.level
        for mate in sorted(sr["mate"].unique().to_list(), key=lambda m: -sr.filter(pl.col("mate") == m).height):
            rows = res.filter(pl.col("mate") == mate).to_dicts()
            n, won = sum(r["rounds"] for r in rows), sum(r["won"] for r in rows)
            t = tr.get(mate, {})
            body["teammates"].append(
                {
                    "teammate": {"steamid": str(mate), "name": names.get(mate)},
                    "matches": sr.filter(pl.col("mate") == mate)["match_id"].n_unique(),
                    "rounds_together": n,
                    "confidence": rl(n),
                    "round_wins": {
                        "all": _rate(n, won, rl),
                        **{r["side"]: _rate(r["rounds"], r["won"], rl) for r in rows},
                    },
                    "trades": {
                        k: _rate(t.get(k, {}).get("deaths", 0), t.get(k, {}).get("traded", 0), ev)
                        for k in ("player_traded_mate", "mate_traded_player")
                    },
                    "flash_assists": {k: fl.get(mate, {}).get(k, 0) for k in ("player_for_mate", "mate_for_player")},
                    "team_flashes": {
                        k: tf.get(mate, {}).get(k, 0) for k in ("player_blinded_mate", "mate_blinded_player")
                    },
                    "spacing": sp.get(mate),
                }
            )
        if any(r["context"] == "benchmark" for r in body["matches"]):
            notes.append("some of these matches are benchmark demos (the prospect's past team)")
    else:
        notes.insert(0, f"no stored match has {name or sid} on the same team as one of your current players")
    body["sample"] = {"rounds": rounds_total, "matches": len(ids), "confidence": conf.rounds.level(rounds_total)}
    body["notes"] = notes
    return body
