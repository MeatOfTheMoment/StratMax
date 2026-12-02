"""The MCP server, called in-process through the SDK's client (no demos needed)."""

from __future__ import annotations

import asyncio
import json

from mcp import Client

from stratmax.mcp_server import server
from stratmax.privacy import redact

EXPECTED_TOOLS = {
    "list_plays",
    "get_play",
    "recognise_plays",
    "get_play_report",
    "create_play_from_round",
    "get_round_drawings",
    "list_playlists",
    "get_playlist",
    "create_playlist",
    "add_to_playlist",
    "get_economy_report",
    "get_buy_effectiveness",
    "evaluate_buy_decision",
    "get_team_economy_habits",
    "add_prospect",
    "remove_prospect",
    "list_prospects",
    "get_shared_history",
    "get_fit_report",
    "get_trial_report",
    "evaluate_player",
    "list_demos",
    "get_match",
    "ingest_demo",
    "ingest_inbox",
    "set_match_type",
    "tag_match",
    "list_players",
    "get_player_stats",
    "get_player_profile",
    "get_team_profile",
    "get_timings",
    "compare",
    "list_zones",
    "get_glossary",
}


def call(coro_fn):
    return asyncio.run(coro_fn())


def fresh_server(settings):
    server.app.cache_clear()  # use the test's data folder
    return server.mcp


def test_tools_and_glossary_resource(settings):
    mcp = fresh_server(settings)

    async def go():
        async with Client(mcp, raise_exceptions=True) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            res = await c.read_resource("stratmax://glossary")
            g = await c.call_tool("get_glossary", {"term": "adr"})
            return tools, res, g

    tools, res, g = call(go)
    assert set(tools) >= EXPECTED_TOOLS
    assert all(t.description for t in tools.values())
    side = tools["get_player_stats"].input_schema["properties"]["side"]
    assert "CT" in json.dumps(side)
    assert "metrics" in json.loads(res.contents[0].text)
    assert not g.is_error and "adr" in g.content[0].text


def test_empty_store_and_errors_are_readable(settings):
    mcp = fresh_server(settings)

    async def go():
        async with Client(mcp, raise_exceptions=True) as c:
            demos = await c.call_tool("list_demos", {})
            nobody = await c.call_tool("get_player_stats", {"player": "nobody"})
            bad = await c.call_tool("get_player_stats", {"player": "x", "side": "MID"})
            missing = await c.call_tool("ingest_demo", {"path": "C:/does/not/exist.dem"})
            return demos, nobody, bad, missing

    demos, nobody, bad, missing = call(go)
    assert not demos.is_error and json.loads(demos.content[0].text)["total"] == 0
    assert nobody.is_error and "no player called" in nobody.content[0].text
    assert bad.is_error  # schema validation rejects the side before the tool runs
    assert not missing.is_error and "was not found" in missing.content[0].text


def test_redaction_removes_private_data():
    data = {
        "a": 1,
        "_private_note": "x",
        "notes": [{"text": "ok"}, {"text": "secret", "private": True}, {"text": "no ai", "share_with_ai": False}],
        "nested": {"private": True, "text": "hidden"},
    }
    out = redact(data)
    assert out == {"a": 1, "notes": [{"text": "ok"}]}
