"""Phase 9a: review page data and server (no demos: an empty data folder and small frames)."""

from __future__ import annotations

import polars as pl
from starlette.testclient import TestClient

from stratmax.maps.assets import radar
from stratmax.review.server import make_app
from stratmax.services import review as RV
from stratmax.services.core import App


def test_frames_are_aligned_per_player():
    ticks = pl.DataFrame(
        {
            "tick": [100, 100, 108, 112, 116, 116],
            "steamid": [1, 2, 1, 1, 1, 9],  # 9 is no player of this round (e.g. a coach)
            "X": [1.4, 2.0, 3.0, 4.0, 5.0, 0.0],
            "Y": [0.0] * 6,
            "Z": [0.0] * 6,
            "yaw": [90.2, None, 0.0, 0.0, 0.0, 0.0],
            "health": [100, 100, 90, 80, 0, 100],
            "is_alive": [True, True, True, True, False, True],
        },
        schema_overrides={"steamid": pl.UInt64},
    )
    f = RV.frames(ticks, {1: {}, 2: {}}, 100, 116, 8)
    assert f["tick"] == [100, 108, 116]  # 112 is between samples
    assert f["players"]["1"] == [
        [1, 0, 0, 90, 100, True, 0, None],
        [3, 0, 0, 0, 90, True, 0, None],
        [5, 0, 0, 0, 0, False, 0, None],
    ]  # money is None when the ticks have no balance column
    assert f["players"]["2"] == [[2, 0, 0, 0, 100, True, 0, None], None, None]
    assert "9" not in f["players"]


def test_map_info_matches_the_radar_transform():
    info = RV.map_info("de_nuke")
    rd = radar("de_nuke")
    x, y = 1234.0, -567.0
    assert ((x - info["pos_x"]) / info["scale"], (info["pos_y"] - y) / info["scale"]) == rd.to_pixel(x, y)
    assert info["has_lower"] and info["lower_below"] < 0
    assert not RV.map_info("de_ancient")["has_lower"]


def test_server_is_local_and_read_only(settings):
    client = TestClient(make_app(App(settings)), base_url="http://127.0.0.1")
    assert client.get("/").status_code == 200 and "StratMax" in client.get("/").text
    assert client.get("/api/matches").json() == {"matches": []}
    assert client.get("/api/match/m_nope").status_code == 404
    assert client.get("/api/radar/de_nuke").headers["content-type"] == "image/png"
    assert client.get("/api/radar/de_ancient?lower=1").status_code == 404
    assert client.get("/static/review.js").headers["cache-control"] == "no-cache"
    assert client.get("/static/../services/core.py").status_code == 404
    assert client.post("/api/matches").status_code == 405
    other = TestClient(make_app(App(settings)), base_url="http://evil.example")
    assert other.get("/api/matches").status_code == 400  # another host name: refused (DNS rebinding)


def test_last_alive_is_not_a_missing_trade():
    """Owner's report (2026-11-26): the last player alive was flagged for having nobody to trade."""
    from stratmax.services.positioning import _factors
    from stratmax.settings.analysis import Duels

    lost = pl.DataFrame(
        {
            "trade_support": [0, 0, 1],
            "alone": [True, True, False],
            "teammates_alive": [0, 2, 3],
            "exposed_to": [1, 1, 1],
            "blinded": [False] * 3,
            "speed_at_first_shot": [0.0] * 3,
            "health": [100] * 3,
            "smoke_between": [False] * 3,
            "in_fire": [False] * 3,
            "hit_first": [True] * 3,
        }
    )
    f = _factors(lost, Duels())
    assert f["last_alive"] == 1 and f["no_trade_support"] == 1 and f["alone"] == 1


def _names():
    from pathlib import Path

    return RV.Names(Path(__file__).resolve().parents[2] / "config")


def test_item_labels_and_slot_order():
    n = _names()
    assert n.weapon("ak47") == "AK-47" and n.weapon("knife_karambit") == "Knife" and n.weapon("inferno") == "Fire"
    assert n.weapon("something_new") == "something_new"
    got = n.loadout(
        ["M9 Bayonet", "Flashbang", "USP-S", "C4 Explosive", "Flashbang", "AK-47", "High Explosive Grenade"]
    )
    assert got == ["AK-47", "USP-S", "Knife", "Flashbang", "Flashbang", "HE Grenade", "C4"]


def test_loadouts_start_with_what_was_carried_at_the_round_start():
    inv = pl.DataFrame(
        {
            "tick": [50, 120, 150, 300],
            "steamid": [1, 1, 1, 1],
            "items": [["Glock-18"], ["Glock-18", "AK-47"], ["Glock-18"], ["AK-47"]],
            "helmet": [False, True, True, True],
            "kit": [False] * 4,
        },
        schema_overrides={"steamid": pl.UInt64},
    )
    out = RV.loadouts(inv, {1: {}}, 100, 200, _names())
    assert out["1"] == [
        [100, ["Glock-18"], False, False],
        [120, ["AK-47", "Glock-18"], True, False],
        [150, ["Glock-18"], True, False],
    ]


def test_kill_feed_takes_blind_and_air_from_the_game():
    kills = pl.DataFrame(
        {
            "tick": [10, 20],
            "attacker_name": ["a", None],
            "attacker_side": ["T", None],
            "assister_name": ["b", None],
            "assister_side": ["T", None],
            "assist_flash": [True, False],
            "weapon": ["awp", "planted_c4"],
            "noscope": [True, False],
            "thrusmoke": [False, False],
            "penetrated": [1, 0],
            "headshot": [True, False],
            "victim_name": ["v", "w"],
            "victim_side": ["CT", "CT"],
            "victim_steamid": [7, 8],
            "victim_x": [0.0, None],
            "victim_y": [0.0, None],
            "victim_z": [0.0, None],
        },
        schema_overrides={"victim_steamid": pl.UInt64},
    )
    flags = pl.DataFrame(
        {"tick": [10], "victim_steamid": [7], "attacker_blind": [True], "attacker_in_air": [False]},
        schema_overrides={"victim_steamid": pl.UInt64},
    )
    a, b = RV.kill_feed(kills, flags, _names())
    assert (a["weapon"], a["noscope"], a["wallbang"], a["attacker_blind"], a["in_air"], a["flash_assist"]) == (
        "AWP",
        True,
        True,
        True,
        False,
        True,
    )
    assert b["weapon"] == "C4" and not b["attacker_blind"] and b["x"] is None


def test_inventory_rows_are_kept_only_when_something_changes():
    from stratmax.ingest.parsers.demoparser2_adapter import keep_changes

    df = pl.DataFrame(
        {
            "tick": [1, 2, 3, 4, 1],
            "steamid": [1, 1, 1, 1, 2],
            "inventory": [["a"], ["a"], ["a"], ["a", "b"], None],
            "has_helmet": [False, False, True, True, False],
            "has_defuser": [False] * 5,
        },
        schema_overrides={"steamid": pl.UInt64},
    )
    out = keep_changes(df)
    assert out.select("tick", "steamid").rows() == [(1, 1), (1, 2), (3, 1), (4, 1)]


def test_reworked_replay_page(settings):
    """12e: score bar, player cards on both sides, one toolbar with panels, timeline, help box."""
    client = TestClient(make_app(App(settings)), base_url="http://127.0.0.1")
    page = client.get("/replay").text
    for part in (
        'id="scorebar"',
        'id="cardsA"',
        'id="cardsB"',
        'id="toolbar"',
        'id="panel"',
        'id="rounds"',
        'id="marks"',
        'id="help"',
        "/static/replay.js",
        "/static/replay.css",
    ):
        assert part in page, part
    for panel in ("events", "mistakes", "draw", "playlist", "clip", "playbook"):
        assert f'data-panel="{panel}"' in page and f'data-p="{panel}"' in page, panel
    assert "renderCards" in client.get("/static/replay.js").text
