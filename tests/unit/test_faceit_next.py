"""Phase 6 step 3 (D-124): my team's next FACEIT match, from watched leagues and pasted match room links."""

from __future__ import annotations

import time

import pytest

from stratmax.faceit.client import FaceitError
from stratmax.services import faceit_next as FN
from stratmax.services.core import App
from stratmax.storage import catalog

MID = "1-ec1250d1-6e84-ac1c-8057-a8b77e6dd3a9"
CID = "2c0a02fb-5760-9c7f-e36b-629b933b311b"
US = [f"7656119800000000{i}" for i in range(5)]


def _match(mid=MID, status="SCHEDULED", when=1796490000, us_side="faction1", us_id=None, other="Rivals"):
    them = {"faction_id": "3f1e9f80-45f0-3adb-cae5-7c630d7d150c", "name": other, "roster": []}
    ours = {
        "faction_id": us_id or "05898f68-6052-e571-0b71-c13045c6a42b",
        "name": "Night Owls",
        "roster": [{"game_player_id": s} for s in US[:4]],
    }
    teams = {"faction1": ours, "faction2": them} if us_side == "faction1" else {"faction1": them, "faction2": ours}
    return {
        "match_id": mid,
        "status": status,
        "scheduled_at": when,
        "round": 2,
        "best_of": 3,
        "competition_name": "S60 NA Main - Playoffs",
        "teams": teams,
        "faceit_url": f"https://www.faceit.com/{{lang}}/cs2/room/{mid}",
    }


class Stub:
    def __init__(self, matches=None, league=None):
        self.matches, self.league, self.calls = matches or {}, league or {}, []
        self.refresh, self.last_at = False, None

    def data_age_note(self):
        return None

    def get(self, path, params=None, ttl=0.0):
        self.calls.append((path, params))
        if path.startswith("matches/"):
            mid = path.split("/", 1)[1]
            if mid not in self.matches:
                raise FaceitError("FACEIT does not know that id (404)", 404)
            return self.matches[mid]
        if path.startswith("championships/"):
            typ = (params or {}).get("type")
            return {"items": self.league.get(typ, []) if (params or {}).get("offset", 0) == 0 else []}
        if path == "players":  # roster players not on FACEIT: no histories to read
            raise FaceitError("FACEIT does not know that id (404)", 404)
        raise AssertionError(path)


def test_links_are_read_without_trusting_the_rest():
    assert FN.parse_link(f"https://www.faceit.com/en/cs2/room/{MID.upper()}/scoreboard") == ("match", MID)
    assert FN.parse_link(MID) == ("match", MID)
    assert FN.parse_link(f"https://www.faceit.com/en/championship/{CID}/S60") == ("championship", CID)
    for bad in ("", "https://www.faceit.com/en/esea/league/x", "1-not-an-id"):
        with pytest.raises(ValueError, match="match room"):
            FN.parse_link(bad)


def test_our_side_by_team_id_or_roster_and_entry_is_pure():
    m = _match(us_side="faction2")
    assert FN.our_side(m, set(), set(US)) == "faction2"  # 4 roster players
    assert FN.our_side(m, {"05898f68-6052-e571-0b71-c13045c6a42b"}, set()) == "faction2"  # FACEIT team id
    assert FN.our_side(m, set(), set(US[:2])) is None  # 2 players are not my team
    e = FN.entry(m, "faction2", "link")
    assert e["opponent"] == {"name": "Rivals", "faceit_team_id": "3f1e9f80-45f0-3adb-cae5-7c630d7d150c"}
    assert e["scheduled_ts"] == 1796490000 and e["status"] == "scheduled" and e["best_of"] == 3
    assert e["faceit_url"].startswith("https://www.faceit.com/en/cs2/room/") and e["us"] == "Night Owls"


@pytest.fixture
def app(settings) -> App:
    a = App(settings)
    catalog.migrate(a.layout, a.timeout)
    return a


@pytest.fixture
def roster(monkeypatch):
    monkeypatch.setattr(FN, "_roster", lambda app: set(US))


def test_pasted_match_is_checked_kept_and_drops_out_when_played(app, roster):
    stub = Stub(matches={MID: _match()})
    with pytest.raises(ValueError, match="not in that FACEIT match"):
        FN.add_link(
            app,
            MID,
            Stub(
                matches={
                    MID: _match(us_side="faction1")
                    | {"teams": {"faction1": {"name": "A", "roster": []}, "faction2": {"name": "B", "roster": []}}}
                }
            ),
        )
    with pytest.raises(ValueError, match="no match"):
        FN.add_link(app, "1-12b9377c-be7e-5c94-e8a7-0d9d23929523", stub)
    res = FN.add_link(app, f"https://www.faceit.com/en/cs2/room/{MID}", stub)
    assert res["next"]["opponent"]["name"] == "Rivals" and res["next"]["source"] == "link"
    assert FN.load_pasted(app)["matches"] == [MID]
    stub.matches[MID] = _match(status="FINISHED")
    with pytest.raises(ValueError, match="finished already"):
        FN.add_link(app, MID, stub)
    res = FN.next_matches(app, stub)
    assert res["next"] is None and FN.load_pasted(app)["matches"] == []  # played: gone by itself
    assert any("paste the match room link" in n for n in res["notes"])


def test_watched_championship_lists_my_matches_soonest_first(app, roster):
    later, sooner, other = (
        _match("1-" + c * 8 + "-0000-0000-0000-000000000000", when=w)
        for c, w in (("a", 1796600000), ("b", 1796500000), ("c", 1796400000))
    )
    other["teams"]["faction1"] = {"faction_id": "x", "name": "Someone", "roster": []}
    stub = Stub(league={"upcoming": [later, other, sooner], "ongoing": []})
    FN.add_link(app, f"https://www.faceit.com/en/championship/{CID}/x", stub)
    res = FN.next_matches(app, stub)
    assert [m["scheduled_ts"] for m in res["matches"]] == [1796500000, 1796600000]  # not the match without us
    assert res["watched"] == [{"id": CID, "name": "S60 NA Main - Playoffs", "pasted": True}]
    FN.remove_link(app, CID)
    assert FN.load_pasted(app)["championships"] == []


def test_demo_states_and_rows_are_pure():
    from stratmax.services import faceit_demos as FD

    assert [
        FD.demo_state(*a) for a in ((1, 1, "finished"), (3, 2, "finished"), (2, 0, "finished"), (0, 0, "finished"))
    ] == ["stored", "partly stored", "missing", "no demo on FACEIT"]
    m = _match(status="FINISHED") | {
        "demo_url": ["https://a/1.dem.gz", "https://a/2.dem.gz"],
        "results": {"winner": "faction1", "score": {"faction1": 2, "faction2": 0}},
    }
    r = FD.row(m, "faction1", 1)
    assert r["against"] == "Rivals" and r["result"] == "win" and r["score"] == "2-0"
    assert r["maps_on_faceit"] == 2 and r["demo"] == "partly stored" and "/en/cs2/room/" in r["match_room"]
    bye = _match(other="bye")
    assert FD.is_bye(bye, "faction1") and not FD.is_bye(m, "faction1")


def test_missing_list_from_a_known_league(app, roster, monkeypatch):
    from stratmax.services import faceit_demos as FD

    done = _match(status="FINISHED", when=int(time.time()) - 86400) | {"demo_url": ["https://a/1.dem.gz"]}
    monkeypatch.setattr(FN, "my_competitions", lambda app, now=None, days=0: (set(), [{"id": CID, "name": "S59"}]))
    res = FD.my_league_matches(app, Stub(league={"past": [done]}), only_missing=True)
    assert res["counts"] == {"missing": 1} and res["matches"][0]["demo"] == "missing"
    assert any("download its demo there" in n for n in res["notes"])


def test_league_lists_feed_the_search_for_our_demos():
    from stratmax.services import faceit_demos as FD
    from stratmax.services import faceit_scout as FS

    them = [f"7656119800000001{i}" for i in range(5)]
    m = _match(status="FINISHED") | {"best_of": 1, "results": {"score": {"faction1": 13, "faction2": 6}}}
    m["teams"]["faction2"]["roster"] = [{"game_player_id": s} for s in them[:3]]  # list leaves 2 ids out
    it = FD.as_history_item(m)
    demo = set(US[:4]) | set(them)
    assert len(FS._steam_ids(it) & demo) == 7
    assert FS.candidates([it], demo, (6, 13)) == []  # 8 shared needed on history items
    assert FS.candidates([it], demo, (6, 13), FS.LEAGUE_MIN_SHARED) == [it]  # looser first pass, checked after
    assert FS.candidates([it], demo, (13, 9), FS.LEAGUE_MIN_SHARED) == []  # wrong score
    bo3 = it | {"best_of": 3, "results": {"score": {"faction1": 2, "faction2": 0}}}
    assert FS.candidates([bo3], demo, (13, 9), FS.LEAGUE_MIN_SHARED) == [bo3]  # a Bo3 counts maps: map checked later
