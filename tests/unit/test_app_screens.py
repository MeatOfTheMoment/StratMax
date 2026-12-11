"""Phase 12b: the app's Overview, menu and category pages (an empty data folder)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from mcp import Client
from starlette.testclient import TestClient

from stratmax.mcp_server.server import mcp
from stratmax.review import menu as MENU
from stratmax.review.server import make_app
from stratmax.services.core import App
from stratmax.services.overview import overview


def test_menu_matches_the_console_menu_and_the_tools():
    async def names():
        async with Client(mcp) as c:
            return {t.name for t in (await c.list_tools()).tools}

    tools = asyncio.run(names())
    titles = ["Demos", "My Team", "Players", "Opponents", "Maps", "Benchmarks", "Settings"]  # D-153: the top tabs
    assert [s["title"] for s in MENU.SECTIONS] == titles
    here = {(s["id"], o["id"]) for s in MENU.SECTIONS for o in s["options"]}
    for sec, moved in MENU.MOVED.items():  # an old link's option is now in its new section, and not in the old one
        for opt, to in moved.items():
            assert (to, opt) in here and (sec, opt) not in here, (sec, opt)
    for s in MENU.SECTIONS:
        ids = [o["id"] for o in s["options"]]
        assert len(ids) == len(set(ids)), s["id"]
        for o in s["options"]:
            assert o.get("tools") or o.get("page") or o.get("soon") or o.get("cards"), o
            for t in o.get("tools", []):
                assert t in tools or t in MENU.LOCAL_TOOLS, t
    assert "evaluate_player" not in MENU.all_tools()  # stores demos: not offered as a screen


def test_top_tabs_show_few_sub_tabs_each_with_an_icon():
    """D-153: each section is a top tab; its visible options are sub-tabs with an icon drawn in icons.js."""
    icons = (Path(MENU.__file__).parent / "static" / "icons.js").read_text(encoding="utf-8")
    for s in MENU.SECTIONS:
        assert f"{s['icon']}:" in icons, s["id"]
        shown = [o for o in s["options"] if not o.get("hidden")]
        assert 2 <= len(shown) <= 8, s["id"]
        for o in shown:
            assert o.get("icon") and f"{o['icon']}:" in icons, (s["id"], o["id"])
    for t in MENU.TOP_TABS["before"]:
        assert f"{t['icon']}:" in icons


def test_pages_menu_and_tool_calls(settings):
    c = TestClient(make_app(App(settings), token="tok"), base_url="http://127.0.0.1")
    for path in ("/", "/replay", "/demos", "/benchmarks", "/players", "/teams", "/opponents", "/map", "/setup"):
        r = c.get(path)
        assert r.status_code == 200 and 'content="tok"' in r.text and "/static/shell.js" in r.text, path
    old = c.get("/?match=m_123&round=4", follow_redirects=False)
    assert old.status_code == 307 and old.headers["location"] == "/replay?match=m_123&round=4"
    body = c.get("/api/menu").json()
    menu, sec = body["sections"], {s["id"]: s for s in body["sections"]}
    assert body["moved"]["demos"]["wantlist"] == "benchmarks"
    assert [t["id"] for t in body["top"]["before"]] == ["home", "ask"]
    stats = next(o for o in sec["players"]["options"] if o["id"] == "stats")["tools"][0]
    assert stats["read_only"] and "player" in stats["schema"]["properties"] and stats["description"]
    assert not next(o for o in menu[0]["options"] if o["id"] == "types")["tools"][0]["read_only"]
    assert c.post("/api/tool/list_demos", json={}).status_code == 403  # no token
    h = {"x-stratmax-token": "tok"}
    assert c.post("/api/tool/list_demos", json={}, headers=h).json()["result"]["total"] == 0
    assert c.post("/api/tool/evaluate_player", json={}, headers=h).status_code == 404
    bad = c.post("/api/tool/get_player_stats", json={"player": "nobody"}, headers=h)
    assert bad.status_code == 400 and bad.json()["error"]
    assert "folders" in c.post("/api/tool/@inbox_folders", json={}, headers=h).json()["result"]


def test_overview_of_an_empty_store(settings):
    o = overview(App(settings))
    assert o["record"]["matches"] == 0 and o["latest_official"] is None
    assert not any(a["text"].startswith("No matches of your team") for a in o["alerts"])  # the Next step card says it
    assert all(a["level"] in ("warn", "info") for a in o["alerts"])
    assert [m["map"] for m in o["maps"]] == o["team"]["map_pool"]  # every pool map listed, none played


def test_demos_page_cards_api(settings, tmp_path):
    """D-127: the Demos cards' endpoints on an empty store: token needed for changes, nothing picks every match."""
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / "new.dem").write_bytes(b"x")
    settings.inbox.paths = [tmp_path / "inbox"]  # never the owner's own inbox folder
    c = TestClient(make_app(App(settings), token="tok"), base_url="http://127.0.0.1")
    h = {"x-stratmax-token": "tok"}
    stored = c.get("/api/demos/stored").json()
    assert stored["total"] == 0 and "official" in stored["match_types"]
    assert {t["tag"] for t in stored["add_tags"]} >= {"opponent", "prospect", "trial"}
    assert "my_team" not in {t["tag"] for t in stored["add_tags"]}  # recognised by the roster, not set by hand
    inbox = c.get("/api/demos/inbox").json()
    assert inbox["count"] == 1 and inbox["waiting"] == ["new.dem"] and "match_type" in inbox
    assert c.get("/api/import/status").json() == {"running": False}
    assert c.post("/api/import/start", json={"kind": "paths", "paths": ["x.dem"]}).status_code == 403  # no token
    assert c.post("/api/import/start", json={"kind": "paths", "paths": []}, headers=h).status_code == 400
    assert c.post("/api/import/pick", json={"kind": "everything"}, headers=h).status_code == 400
    r = c.post("/api/demos/type", json={"match": "unknown", "match_type": "scrim"}, headers=h)
    assert r.status_code == 400 and "pick a match" in r.json()["error"]
    assert c.post("/api/demos/tag", json={"match": "m_x", "tag": "friends"}, headers=h).status_code == 400
    assert c.post("/api/demos/tag", json={"match": "m_none", "tag": "opponent"}, headers=h).status_code == 400


def test_demos_missing_card_and_sorting(settings, monkeypatch):
    monkeypatch.delenv("FACEIT_API_KEY", raising=False)
    c = TestClient(make_app(App(settings), token="tok"), base_url="http://127.0.0.1")
    miss = c.get("/api/demos/missing").json()
    assert miss["configured"] is False and "Connections" in miss["why"]
    stored = c.get("/api/demos/stored?sort=map&desc=0").json()
    assert stored["sort"] == "map" and stored["desc"] is False
    assert c.get("/api/demos/stored?sort=nonsense").json()["sort"] == "played"


def test_season_record_counts_current_season_official_only():
    from stratmax.services.overview import season_record

    def m(mid, typ, won):
        return {"match_id": mid, "match_type": typ, "won": won}

    mine = [
        m("a", "official", True),
        m("b", "official", False),
        m("c", "scrim", True),
        m("d", "official", True),
        m("e", "official", True),
        m("f", "official", False),
    ]  # newest first
    comps = {
        "a": "S59 NA Main Playoffs B - Playoffs",
        "b": "S59 NA Main B - Regular Season",
        "c": "North America 5V5 Queue",
        "d": "S59 NA Main B - Regular Season",
        "e": "EMERALD | GROUP F",
        "f": "S58 NA Main Central - Playoffs B",
    }
    r = season_record(mine, comps)
    assert r["season"] == 59
    assert [x["match_id"] for x in r["matches"]] == ["a", "b", "d"]
    assert (r["won"], r["lost"], r["official_not_in_season"]) == (2, 1, 2)
    assert r["by_stage"] == {"playoffs": {"matches": 1, "won": 1}, "regular season": {"matches": 2, "won": 1}}


def test_season_record_without_seasons_counts_every_official_match():
    from stratmax.services.overview import season_record

    mine = [
        {"match_id": "a", "match_type": "official", "won": True},
        {"match_id": "b", "match_type": "scrim", "won": False},
    ]
    r = season_record(mine, {})
    assert r["season"] is None and r["played"] == 1 and r["won"] == 1


def test_season_record_picks_a_season_or_all_time():
    """D-145: the Overview's switch: a given season, the current one, or every official match."""
    from stratmax.services.overview import season_record

    mine = [
        {"match_id": "a", "match_type": "official", "won": True},
        {"match_id": "b", "match_type": "official", "won": False},
        {"match_id": "c", "match_type": "scrim", "won": True},
        {"match_id": "d", "match_type": "official", "won": True},
    ]
    comps = {"a": "S59 NA Main B - Regular Season", "b": "S58 NA Main B - Regular Season", "d": "Some cup"}
    cur = season_record(mine, comps)
    assert (cur["season"], cur["current"], cur["seasons"], cur["played"]) == (59, 59, [59, 58], 1)
    old = season_record(mine, comps, 58)
    assert old["season"] == 58 and [m["match_id"] for m in old["matches"]] == ["b"]
    every = season_record(mine, comps, "all")
    assert every["season"] is None and every["played"] == 3 and every["won"] == 2
    assert season_record(mine, comps, 57)["season"] == 59  # a season with no match falls back to the current one


def test_overview_read_view_and_map_rows():
    import pytest

    from stratmax.services.analysis import AnalysisError
    from stratmax.services.overview import _map_rows, read_view

    assert read_view(None) is None and read_view("current") is None
    assert read_view("all") == "all" and read_view("59") == 59 and read_view("S58") == 58
    with pytest.raises(AnalysisError):
        read_view("last year")
    rows = _map_rows(
        [{"map": "de_nuke", "score": "13-10", "won": True}, {"map": "de_nuke", "score": "8-13", "won": False}],
        ["de_anubis", "de_nuke"],
        lambda n: "x",
    )
    assert [r["map"] for r in rows] == ["de_anubis", "de_nuke"]  # pool order, unplayed pool maps listed
    nuke = rows[1]
    assert (nuke["matches"], nuke["won"], nuke["rounds"], nuke["round_win_pct"]) == (2, 1, 44, 47.7)
