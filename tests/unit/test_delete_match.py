"""Deleting one stored match and everything StratMax keeps for it (D-129), on a tiny catalog with no demos."""

from __future__ import annotations

from datetime import datetime

import pytest
from starlette.testclient import TestClient

from stratmax.review.server import make_app
from stratmax.services import import_job as IJ
from stratmax.services import mistakes
from stratmax.services.core import App
from stratmax.storage import catalog

M1 = "m_0123456789abcdef"  # the match added by mistake
M2 = "m_fedcba9876543210"  # another match that stays
SHARED, ONLY_M1, ROSTER = 111, 222, 333


@pytest.fixture
def app(settings, tmp_path, monkeypatch):
    a = App(settings)
    a.layout.ensure()
    catalog.migrate(a.layout)
    csgo = tmp_path / "csgo"
    (csgo / "stratmax").mkdir(parents=True)
    (csgo / "stratmax" / f"{M1}.dem").write_bytes(b"x")
    (csgo / "stratmax" / f"{M2}.dem").write_bytes(b"y")
    monkeypatch.setattr(mistakes, "cs2_folder", lambda _app: csgo)
    with catalog.write(a.layout) as con:
        for mid, sha in ((M1, "aa11"), (M2, "bb22")):
            con.execute(
                "INSERT INTO matches (match_id, fingerprint, map_name, tick_rate, played_at, team_a_name, team_b_name,"
                " score_a, score_b) VALUES (?, ?, 'de_nuke', 64, ?, 'Alpha', 'Bravo', 13, 7)",
                [mid, sha, datetime(2026, 11, 20)],
            )
            stored = f"demos/{sha[:2]}/{sha}.dem.zst"
            (a.layout.root / stored).parent.mkdir(parents=True, exist_ok=True)
            (a.layout.root / stored).write_bytes(b"zst")
            con.execute(
                "INSERT INTO demo_files (file_sha256, original_name, stored_path, status, match_id) "
                "VALUES (?, 'x.dem', ?, 'ok', ?)",
                [sha, stored, mid],
            )
            con.execute("INSERT INTO match_scopes VALUES (?, 'my_team', '', now(), 'test')", [mid])
            con.execute(
                "INSERT INTO rounds (match_id, round_num, start_tick, freeze_end_tick, end_tick, official_end_tick, "
                "score_a_before, score_b_before) VALUES (?, 1, 0, 1, 2, 3, 0, 0)",
                [mid],
            )
            part = a.layout.parquet / "kills" / f"match_id={mid}"
            part.mkdir(parents=True)
            (part / "part-0.parquet").write_bytes(b"p")
            (a.layout.cache / "duels").mkdir(exist_ok=True)
            (a.layout.cache / "duels" / f"{mid}_v1.json").write_text("{}")
        for mid, sid in ((M1, SHARED), (M2, SHARED), (M1, ONLY_M1), (M1, ROSTER)):
            con.execute("INSERT INTO match_players (match_id, steamid, name) VALUES (?, ?, 'p')", [mid, sid])
        for sid in (SHARED, ONLY_M1, ROSTER):
            con.execute("INSERT INTO players (steamid, last_name) VALUES (?, 'p')", [sid])
            con.execute("INSERT INTO player_names VALUES (?, 'p', ?)", [sid, M1])
        con.execute("INSERT INTO roster_entries (steamid, name, status) VALUES (?, 'me', 'active')", [ROSTER])
        con.execute("INSERT INTO round_drawings (match_id, round_num, shapes) VALUES (?, 1, '[]')", [M1])
        con.execute("INSERT INTO playlist_items VALUES (1, 1, ?, 1, NULL, NULL, NULL)", [M1])
        con.execute("INSERT INTO playlist_items VALUES (1, 2, ?, 1, NULL, NULL, NULL)", [M2])
        con.execute("INSERT INTO want_list_items (url, status, match_ids) VALUES ('u1', 'got', [?])", [M1])
        con.execute("INSERT INTO want_list_items (url, status, match_ids) VALUES ('u2', 'got', [?, ?])", [M1, M2])
        con.execute("INSERT INTO inbox_seen (path, status, file_sha256) VALUES ('C:/in/x.dem', 'ingested', 'aa11')")
    return a


def test_delete_removes_the_match_and_what_it_left(app):
    res = IJ.delete_match(app, M1)
    assert res == {
        "deleted": M1,
        "match": "nuke Alpha 13-7 Bravo",
        "stored_demos_removed": 1,
        "cs2_copy_removed": 1,
    }
    with catalog.read(app.layout) as con:
        q = lambda sql: con.execute(sql).fetchall()  # noqa: E731
        assert q("SELECT match_id FROM matches") == [(M2,)]
        assert q("SELECT match_id FROM demo_files") == [(M2,)]
        assert q("SELECT DISTINCT match_id FROM rounds") == [(M2,)]
        assert q("SELECT match_id FROM match_scopes") == [(M2,)]
        assert q("SELECT count(*) FROM round_drawings") == [(0,)]
        assert q("SELECT match_id FROM playlist_items") == [(M2,)]
        assert q("SELECT url, status, match_ids FROM want_list_items ORDER BY url") == [
            ("u1", "wanted", []),
            ("u2", "got", [M2]),
        ]
        assert q("SELECT count(*) FROM inbox_seen") == [(0,)]
        # a player seen only in the deleted match goes; one seen elsewhere or on the roster stays
        assert q("SELECT steamid FROM players ORDER BY steamid") == [(SHARED,), (ROSTER,)]
        assert q("SELECT steamid, first_match_id FROM player_names ORDER BY steamid") == [
            (SHARED, None),
            (ROSTER, None),
        ]
    root = app.layout.root
    assert not (root / "demos/aa/aa11.dem.zst").exists()
    assert (root / "demos/bb/bb22.dem.zst").exists()
    assert not (app.layout.parquet / "kills" / f"match_id={M1}").exists()
    assert (app.layout.parquet / "kills" / f"match_id={M2}").exists()
    assert sorted(f.name for f in (app.layout.cache / "duels").iterdir()) == [f"{M2}_v1.json"]
    with pytest.raises(Exception):  # noqa: B017 - gone: no longer found
        IJ.delete_match(app, M1)


def test_delete_keeps_a_stored_file_another_match_uses(app):
    with catalog.write(app.layout) as con:
        con.execute("UPDATE demo_files SET stored_path = 'demos/aa/aa11.dem.zst' WHERE match_id = ?", [M2])
    assert IJ.delete_match(app, M1)["stored_demos_removed"] == 0
    assert (app.layout.root / "demos/aa/aa11.dem.zst").exists()


def test_delete_refuses_no_match(app):
    for bad in ("", "unknown", "untyped"):
        with pytest.raises(ValueError):
            IJ.delete_match(app, bad)


def test_delete_route_needs_the_token(app):
    client = TestClient(make_app(app, token="tok"), base_url="http://127.0.0.1")
    assert client.post("/api/demos/delete", json={"match": M1}).status_code == 403
    r = client.post("/api/demos/delete", json={"match": M1}, headers={"x-stratmax-token": "tok"})
    assert r.status_code == 200 and r.json()["deleted"] == M1
    r = client.post("/api/demos/delete", json={"match": ""}, headers={"x-stratmax-token": "tok"})
    assert r.status_code == 400
