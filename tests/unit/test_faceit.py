"""Phase 6a: FACEIT client, match ids in file names, the connection check (fake transport, never online)."""

from __future__ import annotations

import http.server
import json
import threading

import pytest

from stratmax.faceit import client as C
from stratmax.faceit.client import BASE_URL, FaceitClient, FaceitError, Reply, ReplyCache
from stratmax.faceit.ids import match_id_from_names
from stratmax.services import faceit as F
from stratmax.services.core import App
from stratmax.storage import catalog

KEY = "test-key-not-real"
FID = "1-543ae41c-3096-9be4-a285-95f496ecf9db"


class Fake:
    """Answers from a list of replies and records what was asked."""

    def __init__(self, *replies: Reply):
        self.replies, self.calls = list(replies), []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, headers))
        return self.replies.pop(0)


def ok(data, **headers) -> Reply:
    return Reply(200, headers, json.dumps(data).encode())


def make(*replies, **kw) -> tuple[FaceitClient, Fake, list[float]]:
    fake, slept = Fake(*replies), []
    return FaceitClient(KEY, transport=fake, sleep=slept.append, **kw), fake, slept


def test_match_ids_in_names():
    assert match_id_from_names(f"{FID}-1-1.dem") == FID
    assert match_id_from_names("x.dem", f"{FID.upper()}-1-1.dem.zst") == FID
    assert match_id_from_names(f"{FID}-1-1.dem", f"{FID}-1-1.dem.zst", None) == FID
    assert match_id_from_names("Anubis-W-13-6_.dem", None) is None
    other = "1-a9651533-92a9-efcb-d41e-5b5435411e2c"
    assert match_id_from_names(FID, other) is None  # two different ids: don't guess
    assert match_id_from_names(FID + "0") is None  # too long to be an id


def test_key_only_in_the_header():
    c, fake, _ = make(ok({"a": 1}))
    assert c.get("matches/x", {"b": 2, "a": None}) == {"a": 1}
    url, headers = fake.calls[0]
    assert url == f"{BASE_URL}/matches/x?b=2" and headers["Authorization"] == f"Bearer {KEY}"
    assert KEY not in repr(c) and KEY not in url
    for status in (302, 401, 403, 404, 418):
        c, *_ = make(Reply(status, {}, b""))
        with pytest.raises(FaceitError) as e:
            c.get("matches/x")
        assert KEY not in str(e.value) and e.value.status == status
    for bad in ("", "a b", "a\r\nX-Evil: 1"):
        with pytest.raises(FaceitError) as e:
            FaceitClient(bad)
        assert not bad or bad not in str(e.value)
    with pytest.raises(FaceitError, match="path"):
        c.url("matches/../players")
    assert c.url("matches/a?b") == f"{BASE_URL}/matches/a%3Fb"


def test_backoff():
    c, fake, slept = make(Reply(429, {"retry-after": "7"}, b""), Reply(503, {}, b""), ok({"a": 1}))
    assert c.get("x") == {"a": 1} and slept == [7.0, 4.0] and len(fake.calls) == 3
    c, _, slept = make(Reply(429, {"retry-after": "9999"}, b""), ok({}))
    c.get("x")
    assert slept == [c.max_wait]
    c, fake, slept = make(*[Reply(429, {}, b"")] * 4)
    with pytest.raises(FaceitError, match="too many"):
        c.get("x")
    assert len(fake.calls) == 4 and len(slept) == 3
    c, fake, slept = make(Reply(404, {}, b""))
    with pytest.raises(FaceitError):
        c.get("x")
    assert slept == []  # an answer that won't change is not retried


def test_cache_ttl(tmp_path):
    now = [1000.0]
    cache = ReplyCache(tmp_path / "c" / "http.sqlite")
    c, fake, _ = make(ok({"n": 1}), ok({"n": 2}), ok({"n": 3}), cache=cache, clock=lambda: now[0])
    assert [c.get("x", ttl=60)["n"], c.get("x", ttl=60)["n"]] == [1, 1]
    now[0] += 61
    assert c.get("x", ttl=60)["n"] == 2
    assert c.get("x")["n"] == 3 and len(fake.calls) == 3  # ttl 0 always asks
    assert KEY.encode() not in (tmp_path / "c" / "http.sqlite").read_bytes()
    c, *_ = make(Reply(404, {}, b""), cache=cache)
    with pytest.raises(FaceitError):
        c.get("y", ttl=60)
    assert cache.get(c.url("y"), 60, 0) is None  # failures are not cached


def test_paging_and_bad_replies():
    c, fake, _ = make(ok({"items": [{"i": 1}, {"i": 2}]}), ok({"items": [{"i": 3}]}))
    assert [x["i"] for x in c.pages("championships", {"game": "cs2"}, limit=2)] == [1, 2, 3]
    assert "offset=2" in fake.calls[1][0] and "game=cs2" in fake.calls[1][0]
    c, fake, _ = make(*[ok({"items": [{}, {}]})] * 3)
    assert len(list(c.pages("x", limit=2, max_items=3))) == 3 and len(fake.calls) == 2
    for body in (b"<html>", b"[1]"):
        c, *_ = make(Reply(200, {}, body))
        with pytest.raises(FaceitError):
            c.get("x")


def test_real_transport_refuses_redirects():
    """A redirect is never followed: the second host would receive the key (local servers, not the internet)."""
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            got.append(self.path)
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", "/stolen")
            else:
                self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = C.urllib_transport(f"http://127.0.0.1:{srv.server_port}/start", {"Authorization": "Bearer x"}, 5)
    finally:
        srv.shutdown()
        srv.server_close()
    assert r.status == 302 and got == ["/start"]


@pytest.fixture
def app(settings, monkeypatch) -> App:
    monkeypatch.setenv("FACEIT_API_KEY", "")
    monkeypatch.setenv("FACEIT_DOWNLOADS_TOKEN", "")
    a = App(settings)
    catalog.migrate(a.layout, a.timeout)
    with catalog.write(a.layout, a.timeout) as con:
        for mid, name in (("m_1", "Nuke-W.dem"), ("m_2", f"{FID}-1-1.dem")):
            con.execute(
                "INSERT INTO matches (match_id, map_name, team_a_name, team_b_name) VALUES (?, 'de_nuke', 'A', 'B')",
                [mid],
            )
            con.execute(
                "INSERT INTO demo_files (file_sha256, original_name, match_id) VALUES (?, ?, ?)", [mid, name, mid]
            )
            for i in range(10):
                con.execute("INSERT INTO match_players (match_id, steamid) VALUES (?, ?)", [mid, 100 + i])
    return a


def _match(first_id: int) -> dict:
    def team(name, start):
        return {"name": name, "roster": [{"game_player_id": str(start + i)} for i in range(5)]}

    return {
        "teams": {"faction1": team("A", first_id), "faction2": team("B", first_id + 5)},
        "competition_name": "League",
        "started_at": 1_790_000_000,
    }


def test_status_without_key(app, monkeypatch):
    res = F.status(app)
    assert res["matches"] == 2 and res["with_faceit_id"] == 1 and not res["api_key_set"]
    with pytest.raises(FaceitError, match="FACEIT_API_KEY"):
        F.check(app)
    monkeypatch.setenv("FACEIT_API_KEY", KEY)
    res = F.status(app)
    assert res["api_key_set"] and KEY not in json.dumps(res)


def test_check_compares_players_and_stores_nothing(app):
    c, fake, _ = make(ok(_match(100), **{"x-ratelimit-remaining": "9", "date": "x"}))
    res = F.check(app, client=c)
    assert fake.calls[0][0].endswith(f"/matches/{FID}")
    assert res["match_id"] == "m_2" and res["shared_players"] == 10 and res["same_match"]
    assert res["faceit"]["teams"] == ["A", "B"] and res["faceit"]["started_at"].startswith("2026-")
    assert res["rate_limit_headers"] == {"x-ratelimit-remaining": "9"}
    c, *_ = make(ok(_match(103)))
    assert not F.check(app, client=c)["same_match"]
    for odd in ({}, {"teams": []}, {"teams": {"a": {"roster": None}, "b": 3}, "started_at": "soon"}):
        c, *_ = make(ok(odd))
        res = F.check(app, client=c)
        assert res["shared_players"] == 0 and not res["same_match"] and res["faceit"]["started_at"] is None
    with pytest.raises(FaceitError, match="no FACEIT id"):
        F.check(app, "m_1")
    with catalog.read(app.layout, app.timeout) as con:
        n = con.execute("SELECT count(*) FROM matches WHERE faceit_match_id IS NOT NULL").fetchall()[0][0]
    assert n == 0


# --- Phase 6b first part (D-121): match details for stored demos ---------------------------------------------------
def _full(first_id: int, pick: str = "de_nuke", ctype: str = "championship") -> dict:
    m = _match(first_id)
    m["teams"]["faction1"]["faction_id"], m["teams"]["faction2"]["faction_id"] = "t-1", "t-2"
    m.update(
        match_id=FID,
        competition_type=ctype,
        competition_id="c-1",
        region="NA",
        finished_at=1_790_002_000,
        best_of=1,
        voting={"map": {"entities": [{"name": "Nuke"}], "pick": [pick]}},
        results={"winner": "faction2", "score": {"faction1": 10, "faction2": 13}},
        demo_url=["https://demos.faceit-cdn.net/x.dem.gz", "http://not-https/x"],
        faceit_url="https://www.faceit.com/{lang}/cs2/room/" + FID,
    )
    return m


def test_link_details_is_pure_and_strict():
    demo = {str(100 + i): ("A" if i < 5 else "B") for i in range(10)}
    row, why = F.link_details(_full(100), demo, "de_nuke")
    assert row and "10 players" in why
    assert (
        row["team_a_faction"] == "faction1"
        and row["winner"] == "faction2"
        and (row["score1"], row["score2"]) == (10, 13)
    )
    assert row["map_pick"] == "de_nuke" and row["started_at"].year == 2026 and row["started_at"].tzinfo is None
    assert json.loads(row["demo_urls"]) == ["https://demos.faceit-cdn.net/x.dem.gz"]
    assert row["faceit_url"].startswith("https://www.faceit.com/en/")
    swapped = {s: ("B" if k == "A" else "A") for s, k in demo.items()}
    assert F.link_details(_full(100), swapped, "de_nuke")[0]["team_a_faction"] == "faction2"
    assert F.link_details(_full(100, pick="de_mirage"), demo, "de_nuke") == (
        None,
        "FACEIT's map is de_mirage, the demo's de_nuke",
    )
    assert F.link_details(_full(103), demo, "de_nuke")[0] is None  # 7 shared
    stand_in = _full(103)  # 7 in the rosters, 3 more as substitutes who played (one did not)
    stand_in["teams"]["faction1"]["substitutes"] = [{"game_player_id": str(s), "playing": True} for s in (100, 101)]
    stand_in["teams"]["faction1"]["substitutes"] += [{"game_player_id": "102", "playing": None}]
    assert F.link_details(stand_in, demo, "de_nuke")[1].startswith("9 players")
    assert F.link_details({}, demo, "de_nuke")[0] is None


def test_sync_links_dates_and_keeps_owner_types(app, monkeypatch):
    monkeypatch.setenv("FACEIT_API_KEY", KEY)
    with catalog.write(app.layout, app.timeout) as con:
        con.execute("UPDATE match_players SET team_key = CASE WHEN steamid < 105 THEN 'A' ELSE 'B' END")
    c, fake, _ = make(ok(_full(100)))
    res = F.sync(app, client=c, search=False)
    assert [m["match_id"] for m in res["linked"]] == ["m_2"] and res["type_set"] == [
        {"match_id": "m_2", "match_type": "official"}
    ]
    with catalog.read(app.layout, app.timeout) as con:
        row = con.execute(
            "SELECT played_at, played_at_source, competition, faceit_match_id, match_type "
            "FROM matches WHERE match_id = 'm_2'"
        ).fetchone()
        fm = con.execute(
            "SELECT faction1_id, team_a_faction, score2 FROM faceit_matches WHERE match_id='m_2'"
        ).fetchone()
    assert row[0].year == 2026 and row[1:] == ("faceit", "League", FID, "official") and fm == ("t-1", "faction1", 13)
    assert F.sync(app, client=c, search=False)["already_linked"] == 1 and len(fake.calls) == 1  # nothing asked again
    with catalog.write(app.layout, app.timeout) as con:
        con.execute("UPDATE matches SET match_type = 'scrim' WHERE match_id = 'm_2'")
    c, *_ = make(ok(_full(100)))
    res = F.sync(app, refresh=True, client=c, search=False)
    assert res["type_differs"] and res["type_differs"][0]["kept"] == "scrim" and not res["type_set"]
    c, *_ = make(ok(_full(100, pick="de_inferno")))
    res = F.sync(app, refresh=True, client=c, search=False)
    assert not res["linked"] and "de_inferno" in res["not_linked"][0]["why"]


# --- step 2 (D-122): finding our demos in FACEIT histories, scouting -------------------------------------------------
def _hist(mid: str, first: int, score=(13, 9)) -> dict:
    def side(start):
        return {"team_id": f"t{start}", "players": [{"game_player_id": str(start + i)} for i in range(5)]}

    return {
        "match_id": mid,
        "teams": {"faction1": side(first), "faction2": side(first + 5)},
        "results": {"winner": "faction1", "score": {"faction1": score[0], "faction2": score[1]}},
    }


def test_history_candidates_need_players_and_score():
    from stratmax.services import faceit_scout as FS

    demo = {str(100 + i) for i in range(10)}
    items = [_hist("a", 100), _hist("a", 100), _hist("b", 100, (13, 5)), _hist("c", 103), _hist("d", 100, (9, 13))]
    assert [c["match_id"] for c in FS.candidates(items, demo, (9, 13))] == ["a", "d"]  # once each, score either way
    assert FS.candidates([{"match_id": "x", "results": {"score": {"faction1": True}}}], demo, (1, 0)) == []


def test_maps_of_bo1_and_bo3():
    from stratmax.services import faceit_scout as FS

    bo3 = {
        "voting": {"map": {"pick": ["de_ancient", "inferno", "de_nuke"]}},
        "detailed_results": [{"winner": "faction1"}, {"winner": "faction2"}, {}],
    }
    assert FS.maps_of(bo3, "faction2") == [("de_ancient", False), ("de_inferno", True)]
    assert FS.maps_of({}, "faction1") == [] and FS.maps_of({"voting": "x"}, "faction1") == []


def test_scout_without_a_linked_match_says_so(app):
    from stratmax.services import faceit_scout as FS

    res = FS.team_scout(app, "Nobody")
    assert not res["found"] and "Sync" in res["why"] and res["source"] == FS.SOURCE


def test_kept_replies_refresh_and_stand_in_when_faceit_is_down(tmp_path):
    t = [1000.0]
    cache = ReplyCache(tmp_path / "http.sqlite")
    c, fake, _ = make(
        ok({"v": 1}),
        ok({"v": 2}),
        Reply(503, {}, b""),
        Reply(503, {}, b""),
        Reply(503, {}, b""),
        Reply(503, {}, b""),
        Reply(404, {}, b""),
        cache=cache,
        clock=lambda: t[0],
    )
    assert c.get("teams/x", ttl=3600) == {"v": 1}
    t[0] += 60
    assert c.get("teams/x", ttl=3600) == {"v": 1} and len(fake.calls) == 1  # kept copy, not asked again
    c.refresh = True
    assert c.get("teams/x", ttl=3600) == {"v": 2} and len(fake.calls) == 2  # Refresh asks again
    t[0] += 7200
    assert c.get("teams/x", ttl=3600) == {"v": 2} and c.stale == 1  # FACEIT busy (4 tries): the older copy stands in
    assert "2 hours ago" in c.data_age_note() and "could not be reached" in c.data_age_note()
    with pytest.raises(FaceitError):
        c.get("teams/y", ttl=3600)  # a 404 with nothing kept is still an error


def test_a_finished_season_is_kept_longer():
    from stratmax.services import faceit_demos as FD

    day = 86400
    assert FD.is_active([{"finished_at": 100 * day}], 110 * day)  # a match 10 days before it was asked
    assert not FD.is_active([{"finished_at": 100 * day}], 130 * day)  # last match 30 days before: season over
    assert FD.is_active([], 130 * day)  # nothing known: ask again soon
