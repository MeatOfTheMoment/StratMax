"""Phase 12b: the app's Overview, menu and category pages (an empty data folder)."""

from __future__ import annotations

import asyncio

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
    assert [s["title"] for s in MENU.SECTIONS] == [
        "Demos and inbox",
        "Players",
        "Teams",
        "Rounds and maps",
        "Setup and help",
    ]
    for s in MENU.SECTIONS:
        ids = [o["id"] for o in s["options"]]
        assert len(ids) == len(set(ids)), s["id"]
        for o in s["options"]:
            assert o.get("tools") or o.get("page") or o.get("soon"), o
            for t in o.get("tools", []):
                assert t in tools or t in MENU.LOCAL_TOOLS, t
    assert "evaluate_player" not in MENU.all_tools()  # stores demos: not offered as a screen


def test_pages_menu_and_tool_calls(settings):
    c = TestClient(make_app(App(settings), token="tok"), base_url="http://127.0.0.1")
    for path in ("/", "/replay", "/demos", "/players", "/teams", "/rounds", "/setup"):
        r = c.get(path)
        assert r.status_code == 200 and 'content="tok"' in r.text and "/static/shell.js" in r.text, path
    old = c.get("/?match=m_123&round=4", follow_redirects=False)
    assert old.status_code == 307 and old.headers["location"] == "/replay?match=m_123&round=4"
    menu = c.get("/api/menu").json()["sections"]
    stats = next(o for o in menu[1]["options"] if o["id"] == "stats")["tools"][0]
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
    assert o["alerts"][0]["text"].startswith("No matches of your team")
    assert all(a["level"] in ("warn", "info") for a in o["alerts"])
    assert [m["map"] for m in o["maps"]] == o["team"]["map_pool"]  # every pool map listed, none played
