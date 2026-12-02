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
FID = "1-11bfed77-580a-49f5-a17e-46ef2403993a"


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
    other = FID.replace("11bf", "22bf")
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
