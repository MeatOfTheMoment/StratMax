"""Phase 13 (D-120): Steam profiles (no network), connections, the Teams pages and the regrouped menu."""

from __future__ import annotations

import json
import shutil
import urllib.error
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from stratmax.review import menu as MENU
from stratmax.review.server import make_app
from stratmax.services import app_actions as AA
from stratmax.services import steam as ST
from stratmax.services import teampage as TP
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App
from stratmax.settings import load_settings

ROOT = Path(__file__).resolve().parents[2]
SID = "76561190001000107"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
FEED = (
    "<?xml version='1.0'?><profile><steamID64>{sid}</steamID64><steamID><![CDATA[Night <b>Owl]]></steamID>"
    "<avatarFull><![CDATA[https://avatars.fastly.steamstatic.com/abc_full.jpg]]></avatarFull></profile>"
)


@pytest.fixture
def own(tmp_path, monkeypatch):
    root = tmp_path / "proj with space"
    shutil.copytree(ROOT / "config", root / "config", ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setenv("STRATMAX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("STRATMAX_TEAM_FILE", str(ROOT / "tests" / "fixtures" / "my_team.yaml"))
    for k in ("STEAM_WEB_API_KEY", "FACEIT_API_KEY", "LEETIFY_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(ST, "FEED_PAUSE_S", 0)
    return App(load_settings(root))


def fake_steam(calls):
    def get(url, timeout=8):
        calls.append(url)
        if "?xml=1" in url:
            sid = url.split("/profiles/")[1].split("/")[0]
            return FEED.format(sid=sid).encode()
        if "GetPlayerSummaries" in url:
            ids = url.split("steamids=")[1].split(",")
            return json.dumps(
                {
                    "response": {
                        "players": [
                            {
                                "steamid": i,
                                "personaname": "Keyed",
                                "avatarfull": "https://avatars.fastly.steamstatic.com/k.jpg",
                            }
                            for i in ids[:1]
                        ]
                    }
                }
            ).encode()
        return JPEG

    return get


def test_profiles_from_the_public_feed_are_cached(own):
    calls = []
    res = ST.profiles(own, [SID, SID], get=fake_steam(calls), now=1000.0)
    p = res["profiles"][SID]
    assert p["steam_name"] == "Night <b>Owl" and p["avatar"] == f"/api/avatar/{SID}"  # the page escapes names
    assert p["leetify_url"].endswith(SID) and p["profile_url"].endswith(SID)
    assert len(calls) == 1
    ST.profiles(own, [SID], get=fake_steam(calls), now=2000.0)
    assert len(calls) == 1  # cached
    ST.profiles(own, [SID], get=fake_steam(calls), now=1000.0 + 8 * 86400)
    assert len(calls) == 2  # older than profile_days: fetched again
    img = ST.avatar(own, SID, get=fake_steam(calls), now=1000.0 + 8 * 86400)
    assert img and img.read_bytes() == JPEG
    with pytest.raises(AnalysisError):
        ST.profiles(own, ["12345"])  # not a Steam id


def test_rate_limit_backs_off_and_keeps_what_came(own):
    calls = []

    def get(url, timeout=8):
        calls.append(url)
        if len(calls) > 1:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
        return fake_steam([])(url)

    other = "76561190001000782"
    res = ST.profiles(own, [SID, other], get=get, now=100.0)
    assert res["profiles"][SID]["steam_name"] and not res["profiles"][other]["steam_name"]
    assert "wait" in res["problem"]
    ST.profiles(own, [other], get=get, now=200.0)
    assert len(calls) == 2  # waiting: no new request
    assert AA.connections(own, {})["connections"][-1]["light"] in ("amber", "green")


def test_web_api_key_path_and_bad_avatars(own, monkeypatch):
    monkeypatch.setenv("STEAM_WEB_API_KEY", "0" * 32)
    calls = []
    other = "76561190001000782"
    res = ST.profiles(own, [SID, other], get=fake_steam(calls), now=1.0)
    assert res["profiles"][SID]["steam_name"] == "Keyed" and res["profiles"][other]["avatar"] is None
    assert len(calls) == 1  # one call for both

    def not_an_image(url, timeout=8):
        return b"<html>"

    (own.layout.cache / "steam" / f"{SID}.jpg").unlink(missing_ok=True)
    assert ST.avatar(own, SID, get=not_an_image, now=2.0) is None
    with pytest.raises(AnalysisError):
        ST._get("https://example.com/a.jpg")
    assert ST.check_key(own, SID, get=fake_steam([]))["ok"]


def test_connections_keys_go_to_env_only(own, caplog):
    rows = {c["id"]: c for c in AA.connections(own, {})["connections"]}
    assert rows["steam"]["light"] == "grey" and rows["steam_profiles"]["light"] == "green"
    steam = rows["steam"]  # how-to next to the key field (owner, 2026-12-02)
    assert steam["link"] == "https://steamcommunity.com/dev/apikey" and len(steam["steps"]) == 5
    assert any("Domain Name" in s for s in steam["steps"]) and any("$5" in s for s in steam["steps"])
    key = "ABCDEF0123456789ABCDEF0123456789"
    with caplog.at_level("DEBUG"):
        res = AA.connection_key(own, {"service": "steam", "key": key})
    assert key not in json.dumps(res) and key not in caplog.text
    assert f"STEAM_WEB_API_KEY={key}" in (own.settings.home / ".env").read_text(encoding="utf-8")
    assert {c["id"]: c for c in res["connections"]}["steam"]["light"] == "amber"
    chk = AA.connection_check(own, {"service": "steam"}, get=fake_steam([]))
    assert chk["ok"] and {c["id"]: c for c in chk["connections"]}["steam"]["light"] == "green"
    with pytest.raises(AnalysisError):
        AA.connection_key(own, {"service": "steam", "key": "not a key"})
    with pytest.raises(AnalysisError):
        AA.connection_key(own, {"service": "nope", "key": key})
    gone = AA.connection_key(own, {"service": "steam", "key": ""})
    assert gone["removed"] and "STEAM_WEB_API_KEY" not in (own.settings.home / ".env").read_text(encoding="utf-8")


def test_team_pages_on_an_empty_store(own):
    cards = TP.my_team_cards(own)
    assert cards["cards"] and all(c["stats"] is None for c in cards["cards"])
    assert all(c["links"]["leetify"].startswith("https://leetify.com/") for c in cards["cards"])
    assert cards["statuses"] and cards["roles"]
    with pytest.raises(AnalysisError):
        TP.performance(own)
    assert TP.opponents(own)["teams"] == []


def test_note_summary_hides_sensitive_text(own, monkeypatch):
    rows = [
        {
            "player": {"steamid": SID},
            "category": "vision",
            "text": "deuteranopia",
            "date": "2026-12-02",
            "private": False,
            "share_with_ai": True,
        },
        {
            "player": {"steamid": SID},
            "category": "comms",
            "text": "secret",
            "date": "2026-12-03",
            "private": True,
            "share_with_ai": False,
        },
        {
            "player": {"steamid": SID},
            "category": "role",
            "text": "great entry",
            "date": "2026-12-01",
            "private": False,
            "share_with_ai": True,
        },
    ]

    class FakeNotes:
        def __init__(self, app):
            pass

        def list(self, via_ai=False):
            return {"notes": rows}

    import stratmax.services.notes as N

    monkeypatch.setattr(N, "Notes", FakeNotes)
    s = TP._note_summary(own)[SID]
    assert s["total"] == 3 and s["private"] == 1 and s["by_category"] == {"vision": 1, "comms": 1, "role": 1}
    assert s["latest"]["text"] == "great entry"  # not the vision note, not the private one


def test_new_pages_and_menu(own):
    c = TestClient(make_app(own, token="tok"), base_url="http://127.0.0.1")
    for path in ("/team", "/ops", "/opponents", "/connections", "/demos", "/map", "/setup"):
        r = c.get(path)
        assert r.status_code == 200 and 'content="tok"' in r.text, path
    assert c.get("/api/team/cards").json()["cards"]
    assert c.get("/api/team/performance").status_code == 404
    assert c.get("/api/ops").json()["teams"] == []
    assert c.get("/api/faceit/links?ids=" + SID).json()["links"] == {}  # no key: no links
    assert c.get("/api/avatar/123").status_code == 404
    titles = ["Demos", "My Team", "Players", "Opponents", "Maps", "Benchmarks", "Settings"]
    assert [s["title"] for s in MENU.SECTIONS] == titles
    sec = {s["id"]: s for s in MENU.SECTIONS}
    assert sec["teams"]["page"] == "/team" and sec["opponents"]["page"] == "/ops"  # D-153: My Team and The Ops tabs
    assert {o["id"] for o in sec["opponents"]["options"]} == {"ops_page", "habits", "econhabits"}
    h = {"x-stratmax-token": "tok"}
    assert c.post("/api/tool/@connections", json={}, headers=h).json()["result"]["connections"]
