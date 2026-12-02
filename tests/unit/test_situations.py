"""Phase 12g: situation search (the matching parts and the page endpoint, no demos)."""

from __future__ import annotations

import numpy as np
import pytest
from starlette.testclient import TestClient

from stratmax.review.server import make_app
from stratmax.services import situations as S
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App

NAN = np.nan


def test_each_marker_needs_its_own_player_within_the_tolerance():
    # two times, three players; at t0 two players stand on the two markers, at t1 only one marker is covered
    pos = np.array(
        [
            [[0, 0, 0], [1000, 0, 0], [NAN, NAN, NAN]],
            [[0, 0, 0], [5000, 0, 0], [20, 0, 0]],
        ],
        dtype=float,
    )
    marks = np.array([[10, 0, 0], [1000, 10, 0]], dtype=float)
    ok, cost = S.match_side(pos, marks, 100)
    assert ok.tolist() == [True, False] and cost[0] == pytest.approx(20)
    # the same player can't fill two markers that are both near it
    ok, _ = S.match_side(pos[1:], np.array([[5, 0, 0], [15, 0, 0]], dtype=float), 100)
    assert ok.tolist() == [True]  # players 0 and 2 both stand near them
    ok, _ = S.match_side(pos[:1], np.array([[5, 0, 0], [15, 0, 0]], dtype=float), 100)
    assert ok.tolist() == [False]  # only player 0 is near: not enough players
    # height counts twice; a marker without a height ignores it
    assert not S.match_side(np.array([[[0, 0, 100]]], float), np.array([[0, 0, 0]], float), 150)[0][0]
    assert S.match_side(np.array([[[0, 0, 100]]], float), np.array([[0, 0, NAN]], float), 150)[0][0]
    assert S.match_side(pos, np.zeros((0, 3)), 100)[0].all()  # no markers: every moment fits


def test_smokes_must_burn_near_the_marker_at_that_moment():
    times = np.array([100, 200, 300])
    smoke = [np.array([0, 0, 0, 150, 250], dtype=float)]  # burning from tick 150 to 250
    ok, cost = S.match_utility(smoke, np.array([[50, 0, 0]], float), 100, times)
    assert ok.tolist() == [False, True, False] and cost[1] == 50
    assert not S.match_utility(smoke, np.array([[500, 0, 0]], float), 100, times)[0].any()


def test_sketch_is_checked():
    s = S.Sketch.from_dict(
        {"ours": [[1, 2, None]], "tolerance": 250, "phase": "post_plant", "alive_ours": [1, 2], "site": "a"}
    )
    assert s.ours[0][:2] == (1.0, 2.0) and np.isnan(s.ours[0][2]) and s.site == "A" and s.alive_ours == (1, 2)
    for bad in (
        {"ours": [[0, 0]] * 6},
        {"tolerance": 10},
        {"phase": "eco"},
        {"alive_theirs": [3, 1]},
        {"site": "C"},
        {"smokes": [["x", 0]]},
    ):
        with pytest.raises(AnalysisError):
            S.Sketch.from_dict(bad)


def test_search_endpoint_needs_the_token(settings):
    c = TestClient(make_app(App(settings), token="tok"), base_url="http://127.0.0.1")
    body = {"filters": {"map": "nuke"}, "sketch": {}}
    assert c.post("/api/views/search", json=body).status_code == 403
    r = c.post("/api/views/search", json=body, headers={"x-stratmax-token": "tok"})
    assert r.status_code == 400 and "no stored matches" in r.json()["error"]
    assert 'data-mode="search"' in c.get("/maps").text
