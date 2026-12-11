"""Phase 15 (D-145): match report score flow and swing rounds (pure)."""

from __future__ import annotations

from stratmax.analytics import matchflow as MF


def make(results, sides=None, eq=None, buys=None):
    """results: string of A/B winners; sides of team A per round; eq/buys: {round: ((ours, theirs))}."""
    n = len(results)
    rounds = [
        {"round_num": i + 1, "winner_team_key": w, "reason": "elim", "demo_round": i + 2} for i, w in enumerate(results)
    ]
    sides = sides or ["CT" if i < n // 2 else "T" for i in range(n)]
    sd = {}
    for i, s in enumerate(sides):
        sd[(i + 1, "A")] = s
        sd[(i + 1, "B")] = "T" if s == "CT" else "CT"
    bu = {}
    for i in range(n):
        e = (eq or {}).get(i + 1, (4000, 4000))
        b = (buys or {}).get(i + 1, ("full_buy", "full_buy"))
        bu[(i + 1, "A")] = {"buy_type": b[0], "equipment_avg": e[0]}
        bu[(i + 1, "B")] = {"buy_type": b[1], "equipment_avg": e[1]}
    return MF.score_flow(rounds, "A", sd, bu, {1: "A"})


def test_score_flow_counts_from_our_side():
    f = make("AAB")
    assert [r["score"] for r in f] == [[1, 0], [2, 0], [2, 1]]
    assert f[0]["opening"] == "us" and f[1]["opening"] is None and f[2]["won"] is False


def test_pistols_conversions_and_broken_pistols():
    # 4 rounds a half: A wins pistol 1 and converts; B wins pistol 5, A wins round 6
    f = make("AABBBABB", sides=["CT"] * 4 + ["T"] * 4)
    s = MF.swing_rounds(f, max_rounds=8)
    kinds = [(x["round"], x["kind"], x["for"]) for x in s if x["kind"] in ("pistol", "conversion", "broke_pistol")]
    assert kinds == [(1, "pistol", "us"), (2, "conversion", "us"), (5, "pistol", "them"), (6, "broke_pistol", "us")]


def test_upsets_need_less_money_and_a_cheaper_buy():
    f = make(
        "ABA",
        eq={1: (1500, 5000), 2: (4300, 8000), 3: (3000, 3500)},
        buys={1: ("semi_eco", "full_buy"), 2: ("full_buy", "full_buy"), 3: ("force", "full_buy")},
    )
    ups = [x for x in MF.swing_rounds(f, labels={"us": "Alpha", "them": "Beta"}) if x["kind"] == "upset"]
    assert [x["round"] for x in ups] == [1]  # 2: both full buys; 3: not much less money
    assert ups[0]["why"].startswith("Alpha won on semi eco ($1500")


def test_streak_breaks_and_match_point():
    f = make("BBBA" + "A" * 8 + "BBBBBBBBBBB" + "A")
    s = MF.swing_rounds(f, max_rounds=24, streak_min=3)
    assert any(x["round"] == 4 and x["kind"] == "streak_break" and x["for"] == "us" for x in s)
    mp = [x for x in s if x["kind"] == "match_point"]  # 9-12 after round 21: round 22 is their match point
    assert [x["round"] for x in mp] == [22] and "them on match point (9-12)" in mp[0]["why"]


def test_by_buy():
    f = make("AB", buys={1: ("pistol", "pistol"), 2: ("pistol", "pistol")})
    b = MF.by_buy(f, True, lambda n: "x")
    assert b["pistol"] == {"rounds": 2, "won": 1, "win_pct": 50.0, "confidence": "x"}
    assert MF.by_buy(f, False, lambda n: "x")["pistol"]["won"] == 1
