"""Roster history, recognising my team by its players, stand-ins and lineups."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import polars as pl
import pytest

from stratmax.roster import recognition as R
from stratmax.roster import store
from stratmax.settings.team import load_my_team
from stratmax.storage.layout import DataLayout

ROOT = Path(__file__).resolve().parents[2]


def entries(rows):
    return pl.DataFrame(rows, schema=R.ENTRY_SCHEMA, orient="row")


ROSTER = entries(
    [
        (1, "a", "active", None, None, None),
        (2, "b", "active", None, None, None),
        (3, "c", "active", None, None, None),
        (4, "d", "trial", None, date(2026, 11, 1), date(2026, 11, 9)),
        (4, "d", "active", None, date(2026, 11, 10), None),
        (5, "e", "active", None, None, date(2026, 10, 31)),
        (5, "e", "former", None, date(2026, 11, 1), None),
    ]
)


def test_status_at_follows_history():
    early = dict(R.status_at(ROSTER, date(2026, 11, 5)).select("steamid", "status").iter_rows())
    late = dict(R.status_at(ROSTER, date(2026, 11, 20)).select("steamid", "status").iter_rows())
    assert early[4] == "trial" and late[4] == "active"
    assert early[5] == "former" and 5 in late
    old = dict(R.status_at(ROSTER, date(2026, 10, 1)).select("steamid", "status").iter_rows())
    assert old[5] == "active" and 4 not in old


def _match(mid, ours, theirs):
    rows = [(mid, s, "B", f"p{s}") for s in ours] + [(mid, s, "A", f"p{s}") for s in theirs]
    return pl.DataFrame(
        rows,
        schema={"match_id": pl.String, "steamid": pl.UInt64, "team_key": pl.String, "name": pl.String},
        orient="row",
    )


def test_recognise_my_side_by_players_and_mark_stand_ins():
    mp = pl.concat(
        [
            _match("m1", [1, 2, 3, 4, 99], [10, 11, 12, 13, 14]),  # 99 is not on the roster
            _match("m2", [1, 2, 5, 20, 21], [30, 31, 32, 33, 34]),  # e still active then
            _match("m3", [1, 40, 41, 42, 43], [2, 50, 51, 52, 53]),
        ]
    )  # only 1 per side: not us
    dates = pl.DataFrame(
        {
            "match_id": ["m1", "m2", "m3"],
            "played_at": [datetime(2026, 11, 18), datetime(2026, 10, 15), datetime(2026, 11, 18)],
        }
    )
    matches, players = R.recognise(mp, dates, ROSTER, 3)
    got = {r["match_id"]: r for r in matches.to_dicts()}
    assert got["m1"]["my_team_key"] == "B" and got["m1"]["stand_ins"] == ["p99"]
    assert got["m2"]["my_team_key"] == "B" and got["m2"]["roster_players"] == 3  # former player counted back then
    assert got["m3"]["my_team_key"] is None
    st = dict(players.filter(pl.col("match_id") == "m1").select("steamid", "roster_status").iter_rows())
    assert st[99] == "not on roster" and st[4] == "active" and st[10] is None


def test_lineups_and_rounds_with():
    pr = pl.DataFrame(
        {"match_id": ["m"] * 6, "round_num": [1, 1, 2, 2, 3, 3], "steamid": [1, 2, 1, 3, 2, 3], "team_key": ["B"] * 6},
        schema_overrides={"steamid": pl.UInt64},
    )
    lr = R.lineups(pr, pl.DataFrame({"match_id": ["m"], "team_key": ["B"]}))
    assert sorted(R.rounds_with(lr, [1])["round_num"].to_list()) == [1, 2]
    assert R.rounds_with(lr, [1], [2])["round_num"].to_list() == [2]


def test_my_team_config_loads(settings):  # the example team of the tests (tests/fixtures/my_team.yaml)
    mt = load_my_team(settings.config_dir)
    assert mt.team.name == "Night Owls" and mt.team.current_division == "ESEA Main"
    assert mt.team.target_division == "ESEA Advanced" and len(mt.roster_seed) == 5


def test_store_seed_once_and_history(settings):
    layout = DataLayout(settings.data_dir)
    mt = load_my_team(settings.config_dir)
    assert store.ensure_seeded(layout, mt, 10) is True
    assert store.ensure_seeded(layout, mt, 10) is False  # never again
    sid = mt.roster_seed[0].steamid
    res = store.set_entry(layout, 10, sid, "x", "benched", start=date(2026, 12, 1))
    assert res["closed_previous"]
    e = store.entries(layout, 10).filter(pl.col("steamid") == sid).sort("start_date", nulls_last=False)
    assert e["status"].to_list() == ["active", "benched"]
    assert e["end_date"][0] == date(2026, 11, 30)
    assert store.set_entry(layout, 10, sid, None, "benched", role="awp")["action"] == "updated"
    with pytest.raises(ValueError):
        store.set_entry(layout, 10, sid, None, "captain")
