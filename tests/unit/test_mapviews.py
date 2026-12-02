"""Phase 9c: heatmaps and the round overlay (pure parts and the page server, no demos)."""

from __future__ import annotations

from datetime import date

import polars as pl
import pytest
from starlette.testclient import TestClient

from stratmax.analytics import heatmap as H
from stratmax.maps.assets import radar
from stratmax.review.server import make_app
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App
from stratmax.services.mapviews import MapFilters
from stratmax.services.review import map_info


def test_score_situations():
    r = pl.DataFrame(
        {
            "us": [3, 1, 2, 12, 11],
            "them": [1, 3, 2, 11, 12],
            "mp_ours": [False, False, False, True, False],
            "mp_theirs": [False, False, False, False, True],
        }
    )
    assert H.score_filter(r, "ahead")["us"].to_list() == [3, 12]
    assert H.score_filter(r, "behind")["us"].to_list() == [1, 11]
    assert H.score_filter(r, "tied")["us"].to_list() == [2]
    assert H.score_filter(r, "match_point_ours")["us"].to_list() == [12]
    assert H.score_filter(r, "match_point")["us"].to_list() == [12, 11]
    assert H.score_filter(r, None).height == 5
    with pytest.raises(ValueError):
        H.score_filter(r, "winning")


def test_holding_is_slow_horizontal_movement():
    s = pl.DataFrame({"velocity_X": [0.0, 30.0, 100.0, None], "velocity_Y": [0.0, 30.0, 0.0, 0.0]})
    # 30/30 is 42 u/s: not holding at 40; falling straight down (no X/Y speed) still counts
    assert H.holding(s, 40)["velocity_X"].to_list() == [0.0, None]


def test_radar_pixels_and_level_match_the_replay_transform():
    mi = map_info("de_nuke")
    df = pl.DataFrame({"X": [1234.0, -500.0], "Y": [-567.0, 200.0], "Z": [-300.0, -700.0]})
    out = H.to_radar(df, mi["pos_x"], mi["pos_y"], mi["scale"], mi["lower_below"])
    rd = radar("de_nuke")
    assert (out["px"][0], out["py"][0]) == pytest.approx(rd.to_pixel(1234.0, -567.0))
    assert out["level"].to_list() == ["upper", "lower"]
    k = pl.DataFrame({"victim_x": [1234.0], "victim_y": [-567.0], "victim_z": [0.0]})
    assert H.to_radar(k, 0, 0, 1, None, prefix="victim_")["level"].to_list() == ["upper"]


def test_cells_count_per_level_and_drop_points_off_the_radar():
    df = pl.DataFrame(
        {
            "px": [1.0, 7.9, 8.0, 500.0, 1030.0, -2.0],
            "py": [1.0, 2.0, 2.0, 500.0, 5.0, 5.0],
            "level": ["upper", "upper", "upper", "lower", "upper", "upper"],
        }
    )
    cells = H.bin_cells(df, 8, weight=0.5)
    assert cells["upper"] == [[0, 0, 1.0], [1, 0, 0.5]]
    assert cells["lower"] == [[62, 62, 0.5]]
    assert H.peak(cells) == 1.0
    assert H.bin_cells(pl.DataFrame(), 8) == {"upper": [], "lower": []}


def test_overlay_alignment_on_freeze_end_and_plant():
    rounds = pl.DataFrame({"match_id": ["m", "m"], "round_num": [1, 2], "freeze_end_tick": [100, 1000]})
    plants = pl.DataFrame({"match_id": ["m", "m"], "round_num": [2, 2], "tick": [1900, 1700]})
    assert H.align_ticks(rounds, plants, "freeze_end")["zero_tick"].to_list() == [100, 1000]
    p = H.align_ticks(rounds, plants, "plant")
    assert p["round_num"].to_list() == [2] and p["zero_tick"].to_list() == [1700]  # first plant; round 1 had none
    with pytest.raises(ValueError):
        H.align_ticks(rounds, plants, "bomb")


def test_tracks_are_seconds_from_zero_and_empty_when_dead():
    ticks = pl.DataFrame(
        {
            "tick": [96, 128, 128, 160, 160, 192, 192],
            "steamid": [1, 1, 2, 1, 2, 1, 9],
            "X": [0.0, 10.4, 5.0, 20.0, 6.0, 30.0, 0.0],
            "Y": [0.0] * 7,
            "Z": [-1.0] * 7,
            "is_alive": [True, True, True, True, False, True, True],
        },
        schema_overrides={"steamid": pl.UInt64},
    )
    tr = H.tracks(ticks, zero_tick=128, from_tick=128, to_tick=160, tick_rate=64, players=[1, 2])
    assert tr["t"] == [0.0, 0.5]  # 96 is before the start, 192 after the end
    assert tr["players"]["1"] == [[10, 0, -1], [20, 0, -1]]
    assert tr["players"]["2"] == [[5, 0, -1], None]  # dead at 160
    assert "9" not in tr["players"]


def test_filters_from_the_page():
    f = MapFilters.from_params(
        {"map": "nuke", "side": "ct", "lineup": "A, B ,", "from": "2026-11-01", "score": "", "team": " "}
    )
    assert f.map_name == "de_nuke" and f.side == "CT" and f.lineup == ("A", "B")
    assert f.date_from == date(2026, 11, 1) and f.score == "any" and f.team == "my team"
    assert f.described() == {
        "map_name": "de_nuke",
        "team": "my team",
        "side": "CT",
        "lineup": ["A", "B"],
        "scope": "default",
        "date_from": "2026-11-01",
    }
    with pytest.raises(AnalysisError):
        MapFilters.from_params({"map": "nuke", "from": "1.11.2026"})
    with pytest.raises(AnalysisError):
        MapFilters.from_params({})


def test_maps_page_and_api_are_read_only(settings):
    client = TestClient(make_app(App(settings)), base_url="http://127.0.0.1")
    page = client.get("/maps")
    assert page.status_code == 200 and "maps.js" in page.text
    assert client.get("/static/maps.js").headers["cache-control"] == "no-cache"
    opts = client.get("/api/views/options").json()
    assert opts["maps"] == [] and "match_point" in opts["scores"] and "holding" in opts["kinds"]
    assert "default" in opts["scopes"] and any(s.startswith("benchmark:") for s in opts["scopes"])
    assert client.get("/api/views/heatmap").status_code == 404  # no map: a message, not a crash
    assert "no stored matches" in client.get("/api/views/heatmap?map=nuke").json()["error"]
    assert client.get("/api/views/overlay?map=nuke&align=sideways").status_code == 404
    assert client.post("/api/views/heatmap?map=nuke").status_code == 405
