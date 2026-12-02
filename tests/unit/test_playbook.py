"""Phase 9e: the playbook (plays, recognition scores, the store) without demos."""

from __future__ import annotations

import polars as pl
import pytest
from starlette.testclient import TestClient

from stratmax.analytics import playbook as PB
from stratmax.review.server import make_app
from stratmax.services import playbook as PS
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App


def play_dict(**kw):
    d = {
        "name": "B split",
        "map": "de_nuke",
        "side": "T",
        "target_site": "b",
        "slots": [
            {"name": "lurk", "at": {10: [0, 0, 0], 20: [100, 0, 0]}},
            {"name": "entry", "at": {10: [1000, 0, 0], 20: [1200, 0, 0]}},
        ],
        "utility": [{"type": "smoke", "land": [500, 500, 0], "window": [12, 18]}],
    }
    d.update(kw)
    return d


def test_play_is_checked_and_round_trips():
    p = PB.from_dict(play_dict())
    assert p.id == "b-split" and p.target_site == "B" and p.times == [10.0, 20.0] and p.threshold == 0.7
    again = PB.from_dict(PB.to_dict(p))
    assert PB.to_dict(again) == PB.to_dict(p)
    bad = [
        {"side": "X"},
        {"map": "nuke"},
        {"name": ""},
        {"slots": []},
        {"slots": [{"name": "a", "at": {}}]},
        {"slots": [{"name": "a", "at": {300: [0, 0]}}]},
        {"slots": [{"name": "a", "at": {10: [0]}}]},
        {"utility": [{"type": "decoy", "land": [0, 0]}]},
        {"utility": [{"type": "smoke", "land": [0, 0], "window": [20, 10]}]},
        {"target_site": "C"},
        {"threshold": 2},
        {"tolerance": {"distance": 10}},
        {"id": "Not An Id"},
    ]
    for change in bad:
        with pytest.raises(PB.PlayError):
            PB.from_dict(play_dict(**change))


def test_players_are_paired_with_the_nearest_slots():
    p = PB.from_dict(play_dict())
    players = {
        "1": {10.0: (1010, 0, 0), 20.0: (1190, 0, 0)},  # stands where "entry" should
        "2": {10.0: (5, 5, 0), 20.0: (90, 0, 0)},  # ... "lurk"
        "3": {10.0: (3000, 3000, 0), 20.0: None},  # a fifth man elsewhere, dead at 20 s
    }
    assert PB.assign(p, players) == {0: "2", 1: "1"}
    fixed = PB.from_dict(play_dict(slots=[{"name": "lurk", "player": "Zed", "at": {10: [0, 0, 0]}}]))
    assert PB.assign(fixed, players, {"3": "Zed"}) == {0: "3"}  # a fixed player wins even when far away


def test_round_scores():
    p = PB.from_dict(play_dict())
    exact = {"1": {10.0: (1000, 0, 0), 20.0: (1200, 0, 0)}, "2": {10.0: (0, 0, 0), 20.0: (100, 0, 0)}}
    smoke = [{"type": "smoke", "t": 15.0, "x": 520, "y": 480, "z": 0, "by": "a"}]
    s = PB.score_round(p, exact, smoke, "B")
    assert s["score"] == 1.0 and s["matches"] and s["utility"][0]["found"]
    # nobody where the play says, no smoke, planted A: nothing agrees
    far = {"1": {10.0: (5000, 0, 0), 20.0: (5000, 0, 0)}, "2": {10.0: (-5000, 0, 0), 20.0: None}}
    s = PB.score_round(p, far, [], "A")
    assert s["score"] == 0.0 and not s["matches"] and not s["utility"][0]["found"]
    assert s["slots"][1]["checks"][1]["dead"] is False and any(c["dead"] for c in s["slots"][0]["checks"])
    # positions right, smoke late (outside window + tolerance counts half), no plant yet
    late = [{"type": "smoke", "t": 24.0, "x": 500, "y": 500, "z": 0}]
    s = PB.score_round(p, exact, late, None)
    assert s["parts"] == {"positions": 1.0, "utility": 0.5, "site": 0.25}
    # height counts: the same x/y one floor lower is not the same spot (Nuke)
    below = {k: {t: (x, y, z - 400) for t, (x, y, z) in v.items()} for k, v in exact.items()}
    assert PB.score_round(p, below, smoke, "B")["parts"]["positions"] == 0.0


def test_template_from_a_round_and_spread():
    players = {"1": {10.0: (0, 0, 0), 20.0: (10, 0, 0)}, "2": {10.0: None, 20.0: None}}
    nades = [
        {"type": "smoke", "t": 14.0, "x": 1, "y": 2, "z": 3, "by": "Ann"},
        {"type": "flash", "t": 15.0, "x": 1, "y": 2, "z": 3, "by": "Ann"},
        {"type": "fire", "t": 90.0, "x": 1, "y": 2, "z": 3, "by": "Ann"},  # long after the play's times
    ]
    p = PB.template_from_round("Fast A", "de_nuke", "T", [10, 20], players, {"1": "Ann"}, nades, "A")
    assert [s.name for s in p.slots] == ["Ann"]  # dead at the first time: no slot
    assert [(u.type, u.window) for u in p.utility] == [("smoke", (11.0, 17.0))] and p.target_site == "A"
    sp = PB.spread(p, [players, {"9": {10.0: (300, 0, 0), 20.0: (310, 0, 0)}}])
    assert sp["slots"][0]["n"] == 4 and sp["slots"][0]["largest"] == 300 and sp["suggested_distance"] == 600
    with pytest.raises(PB.PlayError):
        PB.template_from_round("x", "de_nuke", "T", [10], {"2": {10.0: None}}, {}, [], None)


def test_landings_from_the_three_tables():
    smokes = pl.DataFrame(
        {
            "match_id": ["m"],
            "round_num": [1],
            "start_tick": [100],
            "x": [1.0],
            "y": [2.0],
            "z": [3.0],
            "thrower_steamid": [7],
        }
    )
    fires = smokes.with_columns(start_tick=pl.lit(200))
    grenades = pl.DataFrame(
        {
            "match_id": ["m"] * 3,
            "round_num": [1] * 3,
            "entity_id": [5, 5, 6],
            "entity_serial": [1, 1, 1],
            "start_tick": [50, 50, 60],
            "tick": [50, 80, 70],
            "type": ["flashbang", "flashbang", "decoy"],
            "x": [0.0, 9.0, 0.0],
            "y": [0.0] * 3,
            "z": [0.0] * 3,
            "thrower_steamid": [7] * 3,
        }
    )
    out = PB.landings(smokes, fires, grenades)
    assert out.sort("tick").select("type", "tick", "x").rows() == [
        ("flash", 80, 9.0),
        ("smoke", 100, 1.0),
        ("fire", 200, 1.0),
    ]


def test_store_keeps_history_and_refuses_stale_saves(settings):
    app = App(settings)
    a = PS.save_play(app, play_dict(), new=True)["play"]
    b = PS.save_play(app, play_dict(), new=True)["play"]
    assert (a["id"], b["id"]) == ("b-split", "b-split-2")  # same name twice: a new id
    assert [p["name"] for p in PS.list_plays(app, "nuke")["plays"]] == ["B split", "B split"]
    a2 = PS.save_play(app, {**a, "notes": "fast"}, base_updated=a["updated"])["play"]
    assert a2["notes"] == "fast" and a2["created"] == a["created"]
    with pytest.raises(AnalysisError, match="changed elsewhere"):
        PS.save_play(app, {**a, "notes": "old"}, base_updated="2000-01-01 00:00:00")
    with pytest.raises(AnalysisError):
        PS.save_play(app, {**a, "id": "nope"})
    folder = app.layout.root / "playbook" / "de_nuke"
    assert len(list((folder / "history").glob("b-split@*.yaml"))) == 1
    assert "freeze end" in (folder / "b-split.yaml").read_text(encoding="utf-8").splitlines()[1]
    PS.delete_play(app, "b-split-2", "nuke")
    assert [p["id"] for p in PS.list_plays(app)["plays"]] == ["b-split"]
    (folder / "broken.yaml").write_text("name: [", encoding="utf-8")  # a broken file is skipped, not fatal
    assert len(PS.load_plays(app, "de_nuke")) == 1
    with pytest.raises(AnalysisError, match="no play"):
        PS.find_play(app, "C rush")


def test_playbook_page_and_changes_need_the_token(settings):
    app = App(settings)
    PS.save_play(app, play_dict(), new=True)
    c = TestClient(make_app(app, token="tok"), base_url="http://127.0.0.1")
    assert 'content="tok"' in c.get("/playbook").text
    assert c.get("/api/playbook?map=nuke").json()["plays"][0]["id"] == "b-split"
    p = c.get("/api/playbook/de_nuke/b-split").json()
    assert c.post("/api/playbook/de_nuke/b-split", json={"play": p}).status_code == 403
    h = {"x-stratmax-token": "tok"}
    r = c.post(
        "/api/playbook/de_nuke/b-split", json={"play": {**p, "notes": "x"}, "base_updated": p["updated"]}, headers=h
    )
    assert r.status_code == 200 and r.json()["play"]["notes"] == "x"
    moved = c.post("/api/playbook/de_nuke/b-split", json={"play": {**p, "map": "de_dust2"}}, headers=h)
    assert moved.status_code == 400
    assert c.post("/api/playbook/de_nuke/b-split/delete", json={}, headers=h).json()["deleted"] == "B split"


def test_strat_board_plays_from_scratch(settings):
    """12f: a play drawn on the board keeps its drawings (checked like round drawings) and each slot's buy and job."""
    app = App(settings)
    c = TestClient(make_app(app, token="tok"), base_url="http://127.0.0.1")
    h = {"x-stratmax-token": "tok"}
    shapes = [
        {"kind": "arrow", "points": [[0, 0], [100, 50]], "colour": "red", "window": [5, 12]},
        {"kind": "text", "points": [[10, 10]], "text": "wait here"},
    ]
    d = play_dict(shapes=shapes)
    d["slots"][0].update(buy="AK, 2 flashes", job="lurk ramp")
    res = c.post("/api/playbook/new", json={"play": d}, headers=h)
    assert res.status_code == 200, res.text
    p = res.json()["play"]
    assert p["slots"][0]["buy"] == "AK, 2 flashes" and p["slots"][0]["job"] == "lurk ramp"
    assert [x["kind"] for x in p["shapes"]] == ["arrow", "text"] and p["shapes"][0]["window"] == [5.0, 12.0]
    assert PS.get_play(app, p["id"])["shapes"][1]["text"] == "wait here"
    bad = c.post(
        "/api/playbook/new", json={"play": play_dict(shapes=[{"kind": "circle", "points": [[0, 0]]}])}, headers=h
    )
    assert bad.status_code == 400
    assert c.post("/api/playbook/new", json={"play": d}).status_code == 403  # no token
    hz = c.post("/api/playbook/de_nuke/heights", json={"points": [[0, 0, "upper"], [5, 5, "lower"]]}, headers=h)
    assert hz.json() == {"z": [None, None]}  # no stored positions: the page falls back to a guess per floor
