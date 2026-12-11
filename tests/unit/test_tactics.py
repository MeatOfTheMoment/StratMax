"""Their plays (Phase 15, D-145): round distance and average-linkage grouping on small hand-made rounds."""

import numpy as np

from stratmax.analytics import tactics as T

TIMES = [15.0, 30.0]


def _round(spots, nades=(), plant=None, jitter=0.0):
    """Five players standing still at `spots` (x, y) at every time; jitter moves everyone a little."""
    players = {f"p{i}": {t: (x + jitter, y + jitter, 0.0) for t in TIMES} for i, (x, y) in enumerate(spots)}
    return {
        "players": players,
        "nades": [{"type": k, "t": 10.0, "x": x + jitter, "y": y, "z": 0.0} for k, x, y in nades],
        "plant": plant,
    }


A_EXEC = [(0, 0), (100, 0), (200, 0), (300, 0), (400, 0)]
B_EXEC = [(5000, 5000), (5100, 5000), (5200, 5000), (5300, 5000), (5400, 5000)]


def test_identical_rounds_have_distance_zero_and_order_of_players_does_not_matter():
    a = _round(A_EXEC, [("smoke", 50, 50)], "A")
    b = _round(list(reversed(A_EXEC)), [("smoke", 50, 50)], "A")
    d = T.distance_matrix([a, b], TIMES, "T")
    assert d.shape == (2, 2)
    assert d[0, 1] == d[1, 0] == 0.0


def test_far_apart_rounds_are_nothing_alike():
    a = _round(A_EXEC, [("smoke", 50, 50)], "A")
    b = _round(B_EXEC, [("fire", 5050, 5050)], "B")
    d = T.distance_matrix([a, b], TIMES, "T")
    assert abs(d[0, 1] - 1.0) < 1e-9


def test_site_counts_only_on_t_and_dead_players_cost():
    a = _round(A_EXEC, plant="A")
    b = _round(A_EXEC, plant="B")
    assert T.distance_matrix([a, b], TIMES, "T")[0, 1] > 0
    assert T.distance_matrix([a, b], TIMES, "CT")[0, 1] == 0
    c = _round(A_EXEC)
    for t in TIMES:
        c["players"]["p0"][t] = None  # one player dead in c only
    assert T.distance_matrix([_round(A_EXEC), c], TIMES, "CT")[0, 1] > 0


def test_utility_one_round_without_any_is_missing():
    a = _round(A_EXEC, [("smoke", 50, 50)])
    b = _round(A_EXEC)
    late = _round(A_EXEC, [])
    late["nades"] = [{"type": "smoke", "t": 99.0, "x": 50, "y": 50, "z": 0.0}]  # lands after the last time + 5 s
    d = T.distance_matrix([a, b, late], TIMES, "CT")
    assert d[0, 1] > 0
    assert d[1, 2] == 0  # the late smoke does not count


def test_groups_find_two_recurring_plays_and_leave_the_odd_round_out():
    rounds = [_round(A_EXEC, [("smoke", 50, 50)], "A", jitter=j) for j in (0, 40, 80, 120)]
    rounds += [_round(B_EXEC, [("smoke", 5050, 5050)], "B", jitter=j) for j in (0, 60, 90)]
    odd = _round([(2500, 2500 + 100 * i) for i in range(5)], [("fire", 2500, 2500)], None)
    rounds.insert(3, odd)
    g = T.groups(rounds, TIMES, "T", threshold=0.35, min_rounds=3)
    assert [p["members"] for p in g["plays"]] == [[0, 1, 2, 4], [5, 6, 7]]
    assert g["other"] == [3]
    assert g["plays"][0]["medoid"] in (1, 2)  # the middle jitters are the most typical
    assert 0 < g["plays"][0]["spread"] < 0.35


def test_cluster_threshold_and_empty():
    assert T.cluster(np.zeros((0, 0)), 0.3) == []
    d = np.array([[0, 0.1, 0.9], [0.1, 0, 0.8], [0.9, 0.8, 0]])
    assert T.cluster(d, 0.3) == [[0, 1], [2]]
    assert T.cluster(d, 0.95) == [[0, 1, 2]]  # average of 0.9 and 0.8 = 0.85 < 0.95
    assert T.cluster(d, 0.05) == [[0], [1], [2]]


def test_more_than_five_players_keeps_the_five_alive_longest():
    players = {f"p{i}": {15.0: (i, 0, 0), 30.0: (i, 0, 0)} for i in range(5)}
    players["late"] = {15.0: None, 30.0: (9, 9, 0)}
    p = T.positions(players, TIMES)
    assert p.shape == (5, 2, 3)
    assert not np.isnan(p).any()


def test_t_rounds_are_grouped_within_each_planted_site():
    rounds = [_round(A_EXEC, [("smoke", 50, 50)], "A", jitter=j) for j in (0, 30, 60)]
    rounds += [_round(A_EXEC, [("smoke", 50, 50)], "B", jitter=j) for j in (10, 40, 70)]
    split = T.groups(rounds, TIMES, "T", threshold=0.4, min_rounds=3, by_site=True)
    assert sorted(p["members"] for p in split["plays"]) == [[0, 1, 2], [3, 4, 5]]
    # the same rounds without the split: the site part alone (15 %) is not enough to keep them apart
    one = T.groups(rounds, TIMES, "T", threshold=0.4, min_rounds=3, by_site=False)
    assert [p["members"] for p in one["plays"]] == [[0, 1, 2, 3, 4, 5]]
    # CT has no site: by_site changes nothing
    ct = T.groups(rounds, TIMES, "CT", threshold=0.4, min_rounds=3, by_site=True)
    assert [p["members"] for p in ct["plays"]] == [[0, 1, 2, 3, 4, 5]]
