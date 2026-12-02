"""Phase 7a: watchlist rules, where watched players appear, shared history (small fixtures, no demos)."""

from __future__ import annotations

import polars as pl
import pytest

from stratmax.analytics import shared as SH
from stratmax.services import prospects as P
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App
from stratmax.storage import catalog
from stratmax.team_notes import store as S

ROSTER = [76561190001000107, 76561190001000782, 76561190001000276]  # Alpha, Bravo, Charlie
PRO, OTHER = 76561190000000001, 76561190000000002


@pytest.fixture
def app(settings) -> App:
    a = App(settings)
    catalog.migrate(a.layout, a.timeout)
    matches = {  # match -> (benchmark?, players of A, players of B)
        "m_with": (False, [*ROSTER, PRO], [OTHER]),
        "m_against": (False, ROSTER, [PRO, OTHER]),
        "m_bench": (True, [PRO], [OTHER]),
        "m_else": (False, [OTHER], [PRO]),
        "m_none": (False, ROSTER, [OTHER]),
    }
    with catalog.write(a.layout, a.timeout) as con:
        for i, (mid, (bench, ta, tb)) in enumerate(matches.items()):
            con.execute(
                "INSERT INTO matches (match_id, map_name, played_at, match_type, team_a_name, team_b_name, "
                "score_a, score_b) VALUES (?, ?, ?, 'official', 'Aaa', 'Bbb', 13, 7)",
                [mid, "de_nuke" if i < 4 else "de_mirage", f"2026-11-{10 + i} 20:00:00"],
            )
            if bench:
                con.execute("INSERT INTO match_scopes VALUES (?, 'benchmark', 'esea-advanced-na', NULL, 'x')", [mid])
            for tk, players in (("A", ta), ("B", tb)):
                for s in players:
                    con.execute(
                        "INSERT INTO match_players (match_id, steamid, team_key, name, team_name, rounds_played) "
                        "VALUES (?, ?, ?, ?, ?, 20)",
                        [mid, s, tk, f"p{s % 100}", "Aaa" if tk == "A" else "Bbb"],
                    )
        for s in (*ROSTER, PRO, OTHER):
            con.execute("INSERT INTO players (steamid, last_name) VALUES (?, ?)", [s, f"p{s % 100}"])
            con.execute("INSERT INTO player_names (steamid, name) VALUES (?, ?)", [s, f"p{s % 100}"])
    return a


def test_add_list_update_remove(app):
    res = P.add_prospect(app, str(PRO), reason="strong B holds", role="anchor", slot="B anchor")
    assert res["action"] == "added" and res["seen_in"]["matches"] == 4
    assert P.add_prospect(app, "p1", slot="A anchor")["action"] == "updated"
    [p] = P.list_prospects(app)["prospects"]
    assert p["reason"] == "strong B holds" and p["slot"] == "A anchor" and p["role"] == "anchor"
    assert {c: v["matches"] for c, v in p["by_context"].items()} == {
        "with_us": 1,
        "against_us": 1,
        "benchmark": 1,
        "elsewhere": 1,
    }
    assert p["rounds"] == 80 and p["confidence"] and p["roster_status"] is None
    with catalog.read(app.layout, app.timeout) as con:
        assert con.execute("SELECT count(*) FROM match_scopes").fetchall()[0][0] == 1  # nothing was tagged
    assert P.remove_prospect(app, "p1")["removed"] and not P.remove_prospect(app, "p1")["removed"]
    assert P.list_prospects(app)["prospects"] == []
    assert P.add_prospect(app, str(PRO))["action"] == "added"  # a fresh entry, the old one is kept as history


def test_rules_for_adding(app):
    with pytest.raises(AnalysisError, match="on your roster"):
        P.add_prospect(app, str(ROSTER[0]))
    with pytest.raises(AnalysisError, match="role must be"):
        P.add_prospect(app, str(PRO), role="star")
    with pytest.raises(AnalysisError, match="too long"):
        P.add_prospect(app, str(PRO), reason="x" * 301)
    with pytest.raises(AnalysisError, match="no player"):
        P.add_prospect(app, "nobody at all")
    with pytest.raises(AnalysisError):
        P.add_prospect(app, "12345")  # not a steamid64
    unseen = P.add_prospect(app, "76561190000000099")
    assert unseen["seen_in"]["matches"] == 0


def test_new_matches_flag_watched_players(app):
    assert P.flag_new(app, ["m_with", "m_none"]) == {}
    P.add_prospect(app, str(PRO))
    got = P.flag_new(app, ["m_with", "m_against", "m_bench", "m_none"])
    assert set(got) == {"m_with", "m_against", "m_bench"}
    assert "with your team" in got["m_with"][0] and "against your team" in got["m_against"][0]
    assert "benchmark demo" in got["m_bench"][0]


def test_prospect_notes_are_gameplay_only(app):
    from stratmax.services.notes import Notes

    assert S.allowed_categories("prospect") == ("role", "comms", "other")
    notes = Notes(app)
    with pytest.raises(S.NoteError):
        notes.add(str(PRO), "role", "holds B alone")  # not watched: no notes about opponents
    P.add_prospect(app, str(PRO))
    assert notes.add(str(PRO), "role", "holds B alone")["category"] == "role"
    for bad in ("vision", "mental", "hardware"):
        with pytest.raises(S.NoteError):
            notes.add(str(PRO), bad, "x")


def test_shared_history_without_rounds_together(app):
    res = P.shared_history(app, str(OTHER))
    assert res["sample"]["rounds"] == 0 and res["teammates"] == [] and "no stored match" in res["notes"][0]
    with pytest.raises(AnalysisError, match="current players"):
        P.shared_history(app, str(ROSTER[0]))


# --- the pure parts --------------------------------------------------------------------------------------------------

ME, MATE, FOE = 1, 2, 9
RATES = pl.DataFrame({"match_id": ["m"], "tick_rate": [100.0]})


def _pr(rows):
    return pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int32,
            "steamid": pl.UInt64,
            "team_key": pl.String,
            "side": pl.String,
        },
        orient="row",
    )


SHARED = SH.shared_rounds(
    _pr(
        [
            ("m", 1, ME, "A", "T"),
            ("m", 1, MATE, "A", "T"),
            ("m", 1, FOE, "B", "CT"),
            ("m", 2, ME, "A", "CT"),
            ("m", 2, MATE, "A", "CT"),
            ("m", 3, ME, "A", "CT"),
            ("m", 3, MATE, "B", "T"),  # opponents in round 3
        ]
    ),
    ME,
    [MATE],
)


def _kills(rows):
    """(round, tick, attacker, attacker side, victim, victim side)"""
    cols = {
        "round_num": pl.Int32,
        "tick": pl.Int32,
        "attacker_steamid": pl.UInt64,
        "attacker_side": pl.String,
        "victim_steamid": pl.UInt64,
        "victim_side": pl.String,
    }
    return pl.DataFrame(rows, schema=cols, orient="row").with_columns(
        match_id=pl.lit("m"),
        server_slay=False,
        assister_steamid=pl.lit(None, pl.UInt64),
        assister_side=pl.lit(None, pl.String),
        assist_flash=pl.lit(None, pl.Boolean),
    )


def test_shared_rounds_need_the_same_team():
    assert SHARED.select("round_num", "mate").rows() == [(1, MATE), (2, MATE)]


def test_trades_count_only_deaths_while_the_other_was_alive():
    k = _kills(
        [
            (1, 1000, FOE, "CT", MATE, "T"),
            (1, 1400, ME, "T", FOE, "CT"),  # 4 s later: traded
            (2, 1000, FOE, "T", ME, "CT"),
            (2, 1800, MATE, "CT", FOE, "T"),  # 8 s later: not a trade
        ]
    )
    t = SH.trades(k, SHARED, ME, RATES, 5.25)[MATE]
    assert t["player_traded_mate"] == {"deaths": 1, "traded": 1}
    assert t["mate_traded_player"] == {"deaths": 1, "traded": 0}
    dead_first = _kills([(1, 900, FOE, "CT", ME, "T"), (1, 1000, FOE, "CT", MATE, "T")])
    t = SH.trades(dead_first, SHARED, ME, RATES, 5.25)[MATE]
    assert "player_traded_mate" not in t and t["mate_traded_player"] == {"deaths": 1, "traded": 0}


def test_flashes_spacing_and_results():
    k = _kills([(1, 1000, MATE, "T", FOE, "CT")])
    blinds = pl.DataFrame(
        {
            "match_id": ["m"] * 3,
            "round_num": [1, 1, 2],
            "tick": [950, 800, 500],
            "attacker_steamid": [ME, ME, MATE],
            "attacker_side": ["T", "T", "CT"],
            "victim_steamid": [FOE, MATE, ME],
            "victim_side": ["CT", "T", "CT"],
            "duration": [2.0, 1.5, 0.4],
        },
        schema_overrides={
            "round_num": pl.Int32,
            "tick": pl.Int32,
            "attacker_steamid": pl.UInt64,
            "victim_steamid": pl.UInt64,
        },
    )
    assert SH.flash_help(k, blinds, SHARED, ME, RATES) == {MATE: {"player_for_mate": 1}}
    assert SH.team_flashes(blinds, SHARED, ME, 1.0) == {MATE: {"player_blinded_mate": 1}}
    rounds = pl.DataFrame(
        {
            "match_id": ["m"] * 2,
            "round_num": [1, 2],
            "freeze_end_tick": [100, 100],
            "end_tick": [1000, 1000],
            "winner_team_key": ["A", "B"],
        },
        schema_overrides={"round_num": pl.Int32},
    )
    pos = pl.DataFrame(
        {
            "match_id": ["m"] * 6,
            "round_num": [1] * 6,
            "tick": [50, 50, 200, 200, 300, 300],  # the first pair is in freeze time
            "steamid": [ME, MATE] * 3,
            "x": [0.0, 1.0, 0.0, 300.0, 0.0, 3000.0],
            "y": [0.0] * 6,
            "z": [0.0] * 6,
            "health": [100] * 6,
        },
        schema_overrides={"round_num": pl.Int32, "steamid": pl.UInt64},
    )
    s = SH.spacing(pos, SHARED, ME, rounds, 1200)[MATE]
    assert s == {"median_distance": 1650, "share_of_time_within_trade_range": 0.5, "rounds": 1}
    assert SH.spacing(pos.with_columns(health=0), SHARED, ME, rounds, 1200) == {}
    assert SH.round_results(SHARED, rounds).rows() == [(MATE, "CT", 1, 0), (MATE, "T", 1, 1)]
