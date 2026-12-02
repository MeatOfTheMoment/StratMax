"""Phase 9d: drawings and playlists (a tiny catalog, no demos) and their page endpoints."""

from __future__ import annotations

from datetime import datetime

import pytest
from starlette.testclient import TestClient

from stratmax.ingest.pipeline import Ingestor
from stratmax.review.server import make_app
from stratmax.services import coaching as C
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App
from stratmax.storage import catalog

MID = "m_0123456789abcdef"


@pytest.fixture
def app(settings):
    a = App(settings)
    catalog.migrate(a.layout)
    with catalog.write(a.layout) as con:
        con.execute(
            "INSERT INTO matches (match_id, fingerprint, map_name, tick_rate, played_at, team_a_name, team_b_name) "
            "VALUES (?, 'fp', 'de_nuke', 64, ?, 'Alpha', 'Bravo')",
            [MID, datetime(2026, 11, 20)],
        )
        for rn in (1, 2, 3):
            start = rn * 10000
            con.execute(
                "INSERT INTO rounds (match_id, round_num, start_tick, freeze_end_tick, end_tick, official_end_tick, "
                "score_a_before, score_b_before) VALUES (?, ?, ?, ?, ?, ?, 0, 0)",
                [MID, rn, start, start + 1280, start + 7000, start + 7448],
            )
    return a


ARROW = {"kind": "arrow", "points": [[-500, 100.04], [200, 300]], "colour": "cyan"}


def test_shapes_are_checked():
    ok = C.clean_shapes([ARROW, {"kind": "text", "points": [[0, 0]], "text": "  smoke  ", "level": "lower"}])
    assert ok[0] == {"kind": "arrow", "points": [[-500.0, 100.0], [200.0, 300.0]], "colour": "cyan", "level": "upper"}
    assert ok[1]["text"] == "  smoke  " and ok[1]["colour"] == "yellow" and ok[1]["level"] == "lower"
    bad = [
        [{"kind": "circle", "points": [[0, 0]]}],
        [{"kind": "zone", "points": [[0, 0], [1, 1]]}],
        [{"kind": "line", "points": [[0, 0], [1e9, 1]]}],
        [{"kind": "line", "points": [[0, 0], ["a", 1]]}],
        [{"kind": "text", "points": [[0, 0]], "text": " "}],
        [{"kind": "line", "points": [[0, 0], [1, 1]], "colour": "#123456"}],
        [{"kind": "line", "points": [[0, 0], [1, 1]], "level": "attic"}],
        "not a list",
        [ARROW] * 201,
    ]
    for shapes in bad:
        with pytest.raises(AnalysisError):
            C.clean_shapes(shapes)


def test_drawings_round_trip_in_game_coordinates(app):
    r = C.save_drawing(app, MID, 2, [ARROW], "A split", 21280 + 640, 21280 + 1280)
    [d] = r["drawings"]
    assert d["id"] == r["saved"] and d["title"] == "A split" and d["author"] == "owner"
    assert (d["from_s"], d["to_s"]) == (10.0, 20.0) and d["shapes"][0]["points"] == [[-500.0, 100.0], [200.0, 300.0]]
    # edit: new shapes, whole round; ticks outside the round are clamped to it
    r = C.save_drawing(app, MID, 2, [ARROW, ARROW], None, None, None, drawing_id=d["id"])
    assert len(r["drawings"]) == 1 and len(r["drawings"][0]["shapes"]) == 2 and r["drawings"][0]["from_tick"] is None
    clamp = C.save_drawing(app, MID, 2, [ARROW], None, 0, 99999)["drawings"]
    assert {(x["from_tick"], x["to_tick"]) for x in clamp} >= {(20000, 27448)}
    with pytest.raises(AnalysisError):
        C.save_drawing(app, MID, 2, [ARROW], None, 26000, 25000)  # ends before it starts
    with pytest.raises(AnalysisError):
        C.save_drawing(app, MID, 3, [ARROW], drawing_id=d["id"])  # that drawing is on round 2
    with pytest.raises(AnalysisError):
        C.save_drawing(app, MID, 9, [ARROW])
    assert C.round_drawings(app, MID, 1) == []
    C.delete_drawing(app, d["id"])
    assert len(C.round_drawings(app, MID, 2)) == 1


def test_playlist_by_hand(app):
    p = C.create_playlist(app, "Review Tuesday", "anti-ecos")
    assert p["items"] == [] and p["made_by"] == "owner"
    with pytest.raises(AnalysisError):
        C.create_playlist(app, "review tuesday")  # names are unique, ignoring case
    C.add_to_playlist(app, "review tuesday", MID, 1, comment="watch the flash")
    C.add_to_playlist(app, p["id"], MID, 3, 31280, 31280 + 640)
    p = C.add_to_playlist(app, "Review Tuesday", MID, 2)
    assert [(i["seq"], i["round"]) for i in p["items"]] == [(1, 1), (2, 3), (3, 2)]
    assert p["items"][1]["from_s"] == 0.0 and p["items"][1]["to_s"] == 10.0 and p["items"][0]["comment"]
    p = C.move_item(app, "Review Tuesday", 3, -1)
    assert [i["round"] for i in p["items"]] == [1, 2, 3]
    p = C.move_item(app, "Review Tuesday", 1, -1)  # already first: nothing moves
    assert [i["round"] for i in p["items"]] == [1, 2, 3]
    p = C.remove_item(app, "Review Tuesday", 1)
    assert [i["round"] for i in p["items"]] == [2, 3]
    assert C.list_playlists(app)["playlists"][0]["items"] == 2
    assert C.delete_playlist(app, "Review Tuesday") == {"deleted": "Review Tuesday"}
    assert C.list_playlists(app)["playlists"] == []
    with pytest.raises(AnalysisError):
        C.get_playlist(app, "Review Tuesday")
    with pytest.raises(AnalysisError):
        C.create_playlist(app, "x", made_by="someone")


def test_deleting_a_match_deletes_its_drawings_and_items(app):
    C.save_drawing(app, MID, 1, [ARROW])
    C.create_playlist(app, "p")
    C.add_to_playlist(app, "p", MID, 1)
    with catalog.write(app.layout) as con:
        Ingestor._delete_match(con, MID)
    with catalog.read(app.layout) as con:
        assert con.execute("SELECT count(*) FROM round_drawings").fetchone()[0] == 0
        assert con.execute("SELECT count(*) FROM playlist_items").fetchone()[0] == 0


def test_a_better_copy_of_a_match_keeps_its_drawings(app):
    C.save_drawing(app, MID, 1, [ARROW])
    with catalog.write(app.layout) as con:
        Ingestor._delete_match(con, MID, keep_scopes_for="m_new")
        assert con.execute("SELECT match_id FROM round_drawings").fetchone()[0] == "m_new"


def test_page_changes_need_the_token(app):
    client = TestClient(make_app(app, token="tok"), base_url="http://127.0.0.1")
    assert 'content="tok"' in client.get("/").text and 'content="tok"' in client.get("/maps").text
    body = {"shapes": [ARROW], "title": "x"}
    assert client.post(f"/api/drawings/{MID}/1", json=body).status_code == 403
    h = {"x-stratmax-token": "tok"}
    assert (
        client.post(f"/api/drawings/{MID}/1", json=body, headers={**h, "origin": "http://evil.example"}).status_code
        == 403
    )
    r = client.post(f"/api/drawings/{MID}/1", json=body, headers=h)
    assert r.status_code == 200 and r.json()["drawings"][0]["title"] == "x"
    assert client.get(f"/api/drawings/{MID}/1").json()["drawings"][0]["shapes"][0]["kind"] == "arrow"
    bad = client.post(f"/api/drawings/{MID}/1", json={"shapes": [{"kind": "circle"}]}, headers=h)
    assert bad.status_code == 400 and "kind" in bad.json()["error"]
    p = client.post("/api/playlists", json={"name": "Session"}, headers=h).json()
    p = client.post(f"/api/playlists/{p['id']}/add", json={"match": MID, "round": 2}, headers=h).json()
    assert len(p["items"]) == 1 and client.get("/api/playlists").json()["playlists"][0]["name"] == "Session"
    assert client.post(f"/api/playlists/{p['id']}/delete", json={}, headers=h).json() == {"deleted": "Session"}
    assert client.post("/api/clips", json={"match": MID, "round": 1}, headers={}).status_code == 403
    assert client.get("/clips/..%5Cstratmax.duckdb").status_code == 404
    assert client.get("/clips/nothing.gif").status_code == 404
