"""Phase 15 (D-145): leaderboards, the pure ranking, and the folded menu option."""

from __future__ import annotations

from stratmax.benchmarks import leaderboard as LB
from stratmax.review import menu as MENU


def lv(n: int) -> str:
    return "low" if n < 100 else "high"


def field(values, rounds=80):
    return [{"name": f"p{i}", "team": "T", "value": v, "n": rounds, "rounds": rounds} for i, v in enumerate(values)]


def test_rank_of_counts_strictly_better_values():
    assert LB.rank_of(1.0, [1.2, 1.0, 0.9], True) == 2
    assert LB.rank_of(0.5, [0.6, 0.5, 0.4], False) == 2  # fewer deaths per round is better
    assert LB.rank_of(2.0, [], True) == 1


def test_board_places_my_players_and_folds_the_middle():
    f = field([1.5 - i * 0.02 for i in range(30)])  # 1.50 ... 0.92
    mine = [
        {"name": "me", "value": 1.20, "n": 500, "rounds": 500},
        {"name": "thin", "value": 1.9, "n": 30, "rounds": 30},
    ]
    b = LB.board(f, mine, True, 60, lv, top=3, bottom=2)
    assert b["field"] == 30 and b["best"] == 1.5
    (me,) = b["mine"]
    assert me["rank"] == 16 and me["of"] == 31 and me["confidence"] == "high"
    assert b["not_ranked"][0]["name"] == "thin" and "under 60" in b["not_ranked"][0]["why"]
    names = [r.get("name") if "gap" not in r else "gap" for r in b["rows"]]
    # top 3, gap, the field row above me, me, the one below, gap, bottom 2
    assert names[:4] == ["p0", "p1", "p2", "gap"]
    i = names.index("me")
    assert names[i - 1] == "p14" and names[i + 1] == "p15" and names[-3:] == ["gap", "p28", "p29"]
    assert sum(r["gap"] for r in b["rows"] if "gap" in r) == 30 - 3 - 2 - 2


def test_board_leaves_out_thin_field_players():
    f = field([2.0], rounds=20) + field([1.0, 0.8])
    b = LB.board(f, [], True, 60, lv)
    assert b["field"] == 2 and b["rows"][0]["value"] == 1.0 and b["median"] == 0.9


def test_folded_options_point_at_a_tool_of_an_existing_option():
    here = {s["id"]: {o["id"]: o for o in s["options"]} for s in MENU.SECTIONS}
    for sec, folded in MENU.FOLDED.items():
        for old, (new, tool) in folded.items():
            assert old not in here[sec] and tool in here[sec][new]["tools"], (sec, old)
    tier = here["players"]["tier"]
    assert tier["tools"] == ["compare_to_tier", "get_leaderboard", "get_gap_report"]
