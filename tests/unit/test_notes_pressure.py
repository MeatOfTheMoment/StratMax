"""Phase 3b: team note rules and privacy, pressure situations and fights by zone (small fixtures, no demos)."""

from __future__ import annotations

import asyncio
import json
from datetime import date

import polars as pl
import pytest
import yaml
from mcp import Client

from stratmax.analytics import pressure as P
from stratmax.analytics import vision as V
from stratmax.mcp_server import server
from stratmax.services.core import App
from stratmax.services.notes import Notes
from stratmax.team_notes import store as S

SECRET = "zz-private-marker-91"
SHARED = "zz-shared-marker-17"


def level(kind: str, n: int) -> str:
    return "insufficient" if n < 3 else ("low" if n < 10 else "medium")


# --- note rules -------------------------------------------------------------------------------------------------


def test_note_rules_by_roster_status():
    assert S.check_note("mental", "calm on comms", None, "active") == {}
    assert S.check_note("role", "good lurker", None, "prospect") == {}
    for status in ("prospect", "former"):
        with pytest.raises(S.NoteError, match="only for players on your roster"):
            S.check_note("mental", "x", None, status)
    with pytest.raises(S.NoteError, match="No notes about opponents"):
        S.check_note("role", "x", None, None)
    with pytest.raises(S.NoteError, match="category"):
        S.check_note("medical", "x", None, "active")
    assert S.check_note("vision", "x", {"colorblind_type": "Deuteranopia"}, "trial") == {
        "colorblind_type": "deuteranopia"
    }
    with pytest.raises(S.NoteError, match="colorblind_type must be"):
        S.check_note("vision", "x", {"colorblind_type": "purple"}, "active")
    with pytest.raises(S.NoteError, match="belongs on a vision note"):
        S.check_note("role", "x", {"colorblind_type": "protanopia"}, "active")


def test_error_messages_never_repeat_note_text():
    for status, cat in (("prospect", "mental"), (None, "role"), ("active", "nope")):
        with pytest.raises(S.NoteError) as exc:
            S.check_note(cat, SECRET, None, status)
        assert SECRET not in str(exc.value)


def test_shareable():
    assert S.is_shareable({"category": "role"}, "former")
    assert not S.is_shareable({"category": "mental"}, "former")  # left the roster
    assert not S.is_shareable({"category": "role", "private": True}, "active")
    assert not S.is_shareable({"category": "role", "share_with_ai": False}, "active")


def test_note_file_round_trip_is_atomic_yaml(tmp_path):
    f = S.NoteFile(tmp_path / "p" / "team_notes.yaml", tmp_path / "p" / "team_notes.lock")
    with f.edit() as data:
        data.setdefault("1", []).append(S.make_note(1, "role", "a", {}, date(2026, 11, 1), None, True, False))
    text = f.path.read_text(encoding="utf-8")
    assert text.startswith("# StratMax team notes. PRIVATE")
    assert yaml.safe_load(text)["notes"]["1"][0]["category"] == "role"
    assert [p.name for p in f.path.parent.iterdir() if p.suffix == ".tmp"] == []
    assert f.load()["1"][0]["date"] == "2026-11-01"


# --- notes through the service and MCP ---------------------------------------------------------------------------


def _seeded(settings) -> Notes:
    n = Notes(App(settings))
    n.team.entries()  # seed the roster from config/my_team.yaml
    return n


def test_notes_service_and_mcp_privacy(settings):
    notes = _seeded(settings)
    shared = notes.add("Alpha", "role", SHARED)
    private = notes.add("Bravo", "mental", SECRET, private=True)
    unshared = notes.add("Echo", "comms", SECRET, share_with_ai=False)
    with pytest.raises(S.NoteError):
        notes.add("76561190000000001", "role", "x")  # not on the roster: no notes about opponents
    assert len(notes.list()["notes"]) == 3

    server.app.cache_clear()

    async def go():
        async with Client(server.mcp, raise_exceptions=True) as c:
            listed = await c.call_tool("list_team_notes", {})
            one = await c.call_tool("list_team_notes", {"player": "Bravo"})
            upd = await c.call_tool("update_team_note", {"note_id": private["id"], "text": "x"})
            dele = await c.call_tool("delete_team_note", {"note_id": unshared["id"]})
            add = await c.call_tool(
                "add_team_note", {"player": "Charlie", "category": "mental", "text": SECRET, "private": True}
            )
            roster = await c.call_tool("get_roster", {})
            return listed, one, upd, dele, add, roster

    listed, one, upd, dele, add, roster = asyncio.run(go())
    everything = json.dumps([r.content[0].text for r in (listed, one, upd, dele, add, roster)])
    assert SECRET not in everything
    body = json.loads(listed.content[0].text)
    assert [n["id"] for n in body["notes"]] == [shared["id"]] and body["hidden_notes"] == 2
    assert json.loads(one.content[0].text)["notes"] == []
    assert upd.is_error and "not shared with AI" in upd.content[0].text
    assert dele.is_error
    assert json.loads(add.content[0].text)["visible_to_ai"] is False
    assert len(notes.list()["notes"]) == 4  # the AI's private note was saved, just not shown back


def test_former_players_personal_notes_stop_being_shared(settings):
    from stratmax.services.myteam import set_roster_entry

    notes = _seeded(settings)
    n = notes.add("Delta", "vision", "uses a cyan crosshair", {"colorblind_type": "protanopia"})
    assert notes.list(via_ai=True)["notes"][0]["id"] == n["id"]
    set_roster_entry(App(settings), "76561190001000616", "former", start=date(2026, 1, 1))  # Delta
    out = notes.list(via_ai=True)
    assert out["notes"] == [] and out["hidden_notes"] == 1
    with pytest.raises(S.NoteError):
        notes.add("Delta", "mental", "x")
    notes.add("Delta", "role", "x")  # gameplay notes are still fine


def test_logs_never_contain_note_text(settings):
    notes = _seeded(settings)
    notes.add("Alpha", "mental", SECRET)
    logs = App(settings).layout.logs
    for p in logs.rglob("*") if logs.exists() else []:
        if p.is_file():
            assert SECRET not in p.read_text(encoding="utf-8", errors="replace")


# --- pressure -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("own", "opp", "expected"),
    [
        (12, 5, (True, False)),
        (11, 12, (False, True)),
        (12, 12, (False, False)),  # overtime starts: first to 16
        (15, 14, (True, False)),
        (15, 15, (False, False)),  # second overtime: first to 19
        (18, 17, (True, False)),
        (17, 18, (False, True)),
        (3, 4, (False, False)),
    ],
)
def test_match_point(own, opp, expected):
    assert P.match_point_flags(own, opp, 24, 6) == expected


def _rounds(winners: list[str], max_rounds: int = 24) -> pl.DataFrame:
    a = b = 0
    rows = []
    for i, w in enumerate(winners, start=1):
        rows.append(("m", i, w, a, b, 1 if i <= max_rounds // 2 else 2))
        a, b = a + (w == "A"), b + (w == "B")
    return pl.DataFrame(
        rows,
        schema=["match_id", "round_num", "winner_team_key", "score_a_before", "score_b_before", "half"],
        orient="row",
    )


def test_loss_streaks_and_failed_buys():
    winners = ["B", "B", "B", "A", "B", "A"]
    # team A's failed buys (a lost full buy in round 3, a lost force in round 5)
    failed = pl.DataFrame({"match_id": ["m", "m"], "round_num": [3, 5], "team_key": ["A", "A"]})
    rules = pl.DataFrame({"match_id": ["m"], "max_rounds": [24], "ot_max_rounds": [6]})
    ctx = P.team_round_context(_rounds(winners), failed, rules).filter(pl.col("team_key") == "A")
    assert ctx["loss_streak"].to_list() == [0, 1, 2, 3, 0, 1]
    # round 4 follows a lost full buy (round 3); round 6 follows a lost force (round 5)
    assert ctx["after_failed_buy"].to_list() == [False, False, False, True, False, True]


def test_failed_buy_does_not_carry_into_a_new_money_period():
    assert P.money_period(12, 24, 6) != P.money_period(13, 24, 6)
    assert P.money_period(24, 24, 6) != P.money_period(25, 24, 6)  # overtime money reset
    assert P.money_period(25, 24, 6) == P.money_period(27, 24, 6)
    assert P.money_period(27, 24, 6) != P.money_period(28, 24, 6)


def test_duels_around_teammate_death():
    pr = pl.DataFrame(
        {"match_id": ["m"] * 4, "round_num": [1] * 4, "steamid": [1, 2, 3, 4], "team_key": ["A", "A", "B", "B"]},
        schema_overrides={"steamid": pl.UInt64},
    )
    kills = pl.DataFrame(
        {
            "match_id": ["m"] * 3,
            "round_num": [1] * 3,
            "tick": [100, 200, 300],
            "attacker_steamid": [1, 3, 1],  # 1 kills 4 (before), 3 kills 2 (teammate of 1 dies), 1 kills 3 (after)
            "victim_steamid": [4, 2, 3],
        }
    )
    d = P.duels_around_teammate_death(kills, pr).filter(pl.col("steamid") == 1).row(0, named=True)
    assert (d["before_won"], d["after_won"], d["before_lost"], d["after_lost"]) == (1, 1, 0, 0)
    m = P.duel_metrics(P.duels_around_teammate_death(kills, pr), level)
    # after: 1's kill at 300, and both of 3's fights (their teammate 4 died first, at 100)
    assert m["after_first_teammate_death"]["fights"] == 3


def test_observations_need_enough_rounds_and_a_big_difference():
    def g(v, n, conf="medium"):
        return {"value": v, "n": n, "confidence": conf}

    inside = {"confidence": "low", "kills_per_round": g(0.4, 20, "low"), "adr": g(70, 20, "low")}
    other = {"confidence": "medium", "kills_per_round": g(0.8, 60), "adr": g(75, 60)}
    obs = P.observations("after_3plus_losses", inside, other, {"kills_per_round": 0.15, "adr": 15})
    assert len(obs) == 1 and "kills per round lower" in obs[0] and "n=20 vs 60" in obs[0]
    inside["confidence"] = "insufficient"
    assert P.observations("x", inside, other, {"kills_per_round": 0.15}) == []


def test_fights_by_zone_and_low_contrast_spots():
    pr = pl.DataFrame(
        {"match_id": ["m"] * 3, "round_num": [1] * 3, "steamid": [1, 2, 3], "team_key": ["A", "B", "B"]},
        schema_overrides={"steamid": pl.UInt64},
    )
    kills = pl.DataFrame(
        {
            "match_id": ["m"] * 2,
            "round_num": [1] * 2,
            "tick": [100, 300],
            "attacker_steamid": [1, 3],
            "victim_steamid": [2, 1],
        }
    )
    zs = pl.DataFrame(
        {
            "match_id": ["m"] * 2,
            "round_num": [1, 1],
            "steamid": [1, 1],
            "tick": [90, 250],
            "zone": ["outside_red", "secret"],
        },
        schema_overrides={"steamid": pl.UInt64},
    )
    fz = V.with_zone(V.player_fights(kills, pr, 1), zs)
    assert dict(fz.select("zone", "won").iter_rows()) == {"outside_red": True, "secret": False}
    c = V.compare_spots(fz, {"outside_red"}, level)
    assert c["at_low_contrast_spots"]["won"] == 1 and c["elsewhere"]["fights"] == 1


def test_zone_fights_list_their_rounds():
    fz = pl.DataFrame(
        {
            "match_id": ["m", "m", "m", "n"],
            "round_num": [3, 3, 7, 1],
            "tick": [100, 200, 50, 10],
            "won": [True, False, False, True],
            "zone": ["red", "red", "red", "secret"],
            "side": ["CT", "CT", "T", "T"],
            "opponent": ["Harbor Lights"] * 3 + ["Copper Foxes"],
            "seconds": [10.0, 11.5, 3.0, 1.0],
        }
    )
    rows = V.by_zone(fz, level)  # min 3 fights: only "red"
    assert [r["zone"] for r in rows] == ["red"] and rows[0]["rounds"] == 2
    assert rows[0]["fights_in"][0] == {
        "match_id": "m",
        "round": 3,
        "side": "CT",
        "opponent": "Harbor Lights",
        "result": "won",
        "seconds_after_freeze_end": 10.0,
    }
    only = V.by_zone(fz, level, zones={"secret"})  # asked for: listed even with one fight
    assert [r["zone"] for r in only] == ["secret"] and only[0]["fights_in"][0]["opponent"] == "Copper Foxes"


def test_mcp_instructions_forbid_abbreviated_names():
    text = server.INSTRUCTIONS.lower()
    assert "never abbreviate" in text and "team name exactly" in text
