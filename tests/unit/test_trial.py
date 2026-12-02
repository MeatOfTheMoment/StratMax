"""Phase 7c: trial checks against the fit report and the usual lineup; which matches count as trials."""

from __future__ import annotations

import pytest

from stratmax.analytics import trial as T
from stratmax.services import prospects as P
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App
from stratmax.services.trials import trial_report
from stratmax.storage import catalog

LIMITS = {"adr": 15, "kast_pct": 12, "opening_duel_share": 0.10, "opening_win_pct": 15, "round_win_pct": 15}
ROSTER = [76561190001000107, 76561190001000782, 76561190001000276]  # Alpha, Bravo, Charlie
PRO = 76561190000000001


def _side(roles, n, conf="medium"):
    return {"labels": [{"role": r} for r in roles], "evidence": {"rounds": n}, "confidence": conf}


def test_roles_check():
    before = {"CT": _side(["anchor"], 60), "T": _side(["entry"], 60)}
    during = {"CT": _side(["anchor"], 40), "T": _side(["support"], 40)}
    ct, t = T.roles_check(before, during)
    assert ct["reading"] == "as expected" and t["reading"].startswith("different")
    ct, t = T.roles_check(before, {"CT": _side(["anchor"], 5, "insufficient")})
    assert ct["reading"] == t["reading"] == "too few rounds to check" and t["seen"] is None


def _v(value, n=60, conf="medium"):
    return {"value": value, "n": n, "confidence": conf}


def test_numbers_check_needs_a_big_change_and_enough_rounds():
    got = {
        r["what"]: r["reading"]
        for r in T.numbers_check(
            {"adr": _v(80), "kast": _v(70), "opening_share": _v(0.3), "opening_win_pct": _v(50, 4, "insufficient")},
            {"adr": _v(64), "kast": _v(75), "opening_share": _v(0.45), "opening_win_pct": _v(90)},
            LIMITS,
        )
    }
    assert got == {
        "ADR": "lower in the trial",
        "KAST %": "about the same",
        "share of rounds in the first duel": "higher in the trial",
        "opening duel win %": "too few rounds to check",
    }
    assert T.numbers_check({"adr": _v(None)}, {"adr": _v(80)}, LIMITS) == []


def _o(overlap, conf="medium", replaced=False, n=40):
    return {
        "map": "de_nuke",
        "side": "CT",
        "with": "X",
        "overlap": overlap,
        "confidence": conf,
        "replaced": replaced,
        "n": n,
    }


def test_overlap_check_only_for_expected_conflicts():
    assert T.overlap_check([_o(0.7)], [_o(0.6)], 0.5)[0]["reading"] == "still overlaps"
    assert T.overlap_check([_o(0.7)], [_o(0.2)], 0.5)[0]["reading"] == "overlaps less in the trial"
    assert T.overlap_check([_o(0.7)], [], 0.5)[0]["reading"] == "too few rounds to check"
    for skipped in (_o(0.4), _o(0.7, "insufficient"), _o(0.7, replaced=True)):
        assert T.overlap_check([skipped], [_o(0.9)], 0.5) == []


def test_team_differences_are_written_only_when_large_and_not_thin():
    def block(win, n, conf, op=50.0):
        return {
            "round_wins": {"win_pct": win, "n": n, "confidence": conf},
            "opening_duels": {"win_pct": op, "n": n, "confidence": conf},
        }

    [line] = T.team_differences(block(60, 40, "low"), block(40, 100, "medium"), LIMITS, "de_nuke CT")
    assert "round win % higher" in line and "n=40 vs 100" in line
    assert T.team_differences(block(60, 40, "low"), block(50, 100, "medium"), LIMITS, "x") == []
    assert T.team_differences(block(90, 5, "insufficient"), block(40, 100, "medium"), LIMITS, "x") == []
    duels = block(50, 6, "insufficient", op=90.0)
    duels["opening_duels"]["confidence"] = "low"  # six duels are "low" as events, but the rounds behind them are thin
    assert T.team_differences(duels, block(50, 100, "medium", op=40.0), LIMITS, "x") == []
    assert T.team_differences(block(None, 0, "low"), block(40, 100, "medium"), LIMITS, "x") == []


@pytest.fixture
def app(settings) -> App:
    a = App(settings)
    catalog.migrate(a.layout, a.timeout)
    matches = {  # match -> (type, players of A, players of B)
        "m_with": ("official", [*ROSTER, PRO], [1]),
        "m_typed": ("trial", [*ROSTER, PRO], [1]),
        "m_against": ("official", ROSTER, [PRO]),
        "m_without": ("official", ROSTER, [1]),
    }
    with catalog.write(a.layout, a.timeout) as con:
        for mid, (mt, ta, tb) in matches.items():
            con.execute(
                "INSERT INTO matches (match_id, map_name, played_at, match_type, team_a_name, team_b_name) "
                "VALUES (?, 'de_nuke', '2026-11-10 20:00:00', ?, 'Aaa', 'Bbb')",
                [mid, mt],
            )
            for tk, players in (("A", ta), ("B", tb)):
                for s in players:
                    con.execute(
                        "INSERT INTO match_players (match_id, steamid, team_key, name, rounds_played) "
                        "VALUES (?, ?, ?, 'x', 20)",
                        [mid, s, tk],
                    )
    return a


def _tags(app):
    with catalog.read(app.layout, app.timeout) as con:
        return con.execute("SELECT match_id, scope, added_by FROM match_scopes ORDER BY 1").fetchall()


def test_new_matches_with_us_are_marked_trial(app):
    new = ["m_with", "m_against", "m_without"]
    assert P.mark_trials(app, new) == [] and _tags(app) == []  # nobody is watched
    P.add_prospect(app, str(PRO))
    assert [m["match_id"] for m in P.trial_matches(app, PRO)] == ["m_typed"]  # older matches are not tagged by watching
    assert P.mark_trials(app, new) == ["m_with"]
    assert _tags(app) == [("m_with", "trial", "watchlist")]
    assert {m["match_id"] for m in P.trial_matches(app, PRO)} == {"m_with", "m_typed"}
    with catalog.read(app.layout, app.timeout) as con:
        types = dict(con.execute("SELECT match_id, match_type FROM matches").fetchall())
    assert types["m_with"] == "official"  # the match type stays


def test_trial_report_asks_for_trials(app):
    with pytest.raises(AnalysisError, match="watchlist"):
        trial_report(app, str(PRO))
    with catalog.write(app.layout, app.timeout) as con:
        con.execute("UPDATE matches SET match_type = 'scrim' WHERE match_id = 'm_typed'")
    P.add_prospect(app, str(PRO))
    with pytest.raises(AnalysisError, match="no trial matches"):
        trial_report(app, str(PRO))
