"""Pure functions: roster status at a date, which side of a match is my team, and lineups per round."""

from __future__ import annotations

from datetime import date

import polars as pl

from stratmax.settings.team import PLAYING_STATUSES

ENTRY_SCHEMA = {
    "steamid": pl.UInt64,
    "name": pl.String,
    "status": pl.String,
    "role": pl.String,
    "start_date": pl.Date,
    "end_date": pl.Date,
}


def status_at(entries: pl.DataFrame, when: date) -> pl.DataFrame:
    """Each player's roster entry valid on `when` (start/end inclusive; empty dates are open-ended).
    If several overlap, the latest start wins."""
    if entries.height == 0:
        return pl.DataFrame(schema=ENTRY_SCHEMA)
    valid = entries.filter(
        (pl.col("start_date").is_null() | (pl.col("start_date") <= when))
        & (pl.col("end_date").is_null() | (pl.col("end_date") >= when))
    )
    return (
        valid.sort("start_date", nulls_last=False)
        .group_by("steamid", maintain_order=True)
        .last()
        .select(list(ENTRY_SCHEMA))
    )


def recognise(
    match_players: pl.DataFrame, match_dates: pl.DataFrame, entries: pl.DataFrame, min_players: int
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Which team_key is my team in each match, and each player's roster status there.

    match_players: match_id, steamid, team_key, name. match_dates: match_id, played_at (date or datetime).
    Returns (matches: match_id, my_team_key, roster_players, stand_ins, note) and
    (players: match_id, steamid, team_key, roster_status, role, is_my_team).
    A side is my team when at least `min_players` of its players had a playing status (active, stand-in, benched,
    trial) at the match date. Players on my side without such an entry are marked "not on roster"; every player on
    my side who was not "active" then is listed in stand_ins.
    """
    out_m, out_p = [], []
    dates = {
        m: (d.date() if hasattr(d, "date") and callable(d.date) else d)
        for m, d in match_dates.select("match_id", "played_at").iter_rows()
    }
    for (mid,), group in match_players.group_by(["match_id"], maintain_order=True):
        when = dates.get(mid) or date.today()
        st = status_at(entries, when)
        g = group.join(st.select("steamid", "status", "role"), on="steamid", how="left")
        counts = (
            g.filter(pl.col("status").is_in(PLAYING_STATUSES)).group_by("team_key").len().sort("len", descending=True)
        )
        my_key, n, note = None, 0, None
        if counts.height:
            top = counts.row(0)
            if top[1] >= min_players:
                if counts.height > 1 and counts.row(1)[1] == top[1]:
                    note = "roster players on both sides in equal numbers; not assigned"
                else:
                    my_key, n = top[0], int(top[1])
        stand_ins = []
        for sid, tk, status, role, name in g.select("steamid", "team_key", "status", "role", "name").iter_rows():
            mine = my_key is not None and tk == my_key
            rs = status if status else ("not on roster" if mine else None)
            if mine and rs != "active":  # stand-ins, trials, benched or former players and players not on the roster
                stand_ins.append(name or str(sid))
            out_p.append((mid, sid, tk, rs, role, mine))
        out_m.append((mid, my_key, n, stand_ins, note))
    matches = pl.DataFrame(
        out_m,
        schema={
            "match_id": pl.String,
            "my_team_key": pl.String,
            "roster_players": pl.Int32,
            "stand_ins": pl.List(pl.String),
            "note": pl.String,
        },
        orient="row",
    )
    players = pl.DataFrame(
        out_p,
        schema={
            "match_id": pl.String,
            "steamid": pl.UInt64,
            "team_key": pl.String,
            "roster_status": pl.String,
            "role": pl.String,
            "is_my_team": pl.Boolean,
        },
        orient="row",
    )
    return matches, players


def lineups(player_rounds: pl.DataFrame, pairs: pl.DataFrame) -> pl.DataFrame:
    """The set of players my team fielded in each round: match_id, round_num, lineup (sorted steamids)."""
    return (
        player_rounds.join(pairs, on=["match_id", "team_key"])
        .group_by("match_id", "round_num")
        .agg(lineup=pl.col("steamid").sort())
    )


def rounds_with(lineup_rounds: pl.DataFrame, required: list[int], excluded: list[int] | None = None) -> pl.DataFrame:
    """Rounds whose lineup contains every steamid in `required` and none in `excluded`."""
    req = pl.lit(True)
    for s in required:
        req = req & pl.col("lineup").list.contains(s)
    for s in excluded or []:
        req = req & ~pl.col("lineup").list.contains(s)
    return lineup_rounds.filter(req).select("match_id", "round_num")
