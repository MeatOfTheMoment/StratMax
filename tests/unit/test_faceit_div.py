"""Phase 6 step 5 (D-130): division presets from FACEIT, championships found by name, teams and matches per season."""

from __future__ import annotations

import pytest

from stratmax.benchmarks.presets import Preset
from stratmax.faceit.client import FaceitError
from stratmax.services import faceit_div as D
from stratmax.services.core import App
from stratmax.storage import catalog

P1 = "1-fc89255d-2bc9-b625-ef02-6847f41ac053"
CID = "a76e491c-34e3-c9fe-ed91-135b0afd3faf"
PLAYOFFS = "25b88a67-1229-7900-c9d6-2d09642d4a8b"
A, B, C = (f"{x}" * 8 + "-1111-2222-3333-444444444444" for x in "abc")


def _p(division="ESEA Advanced", region="NA"):
    return Preset(
        id="esea-advanced-na",
        name="ESEA Advanced NA",
        tier="division",
        division=division,
        region=region,
        source="faceit",
    )


def test_read_name():
    assert D.read_name("S59 NA Advanced Central - Regular Season") == {
        "season": 59,
        "region": "NA",
        "division": "advanced",
        "stage": "regular season",
        "rest": "Central - Regular Season",
    }
    assert D.read_name("S59 NA Main Playoffs B - Playoffs")["stage"] == "playoffs"
    assert D.read_name("S58 EU Open 10 - Regular Season")["division"] == "open10"
    assert D.read_name("EMERALD | GROUP F") is None
    assert D.read_name("ESEA Elite Season 55 NA Tournament 1 Open Qualifier") is None
    assert D.read_name(None) is None


def test_preset_fits_by_region_and_division():
    adv = D.read_name("S59 NA Advanced Central - Regular Season")
    assert D.division_key(_p()) == "advanced"
    assert D.division_key(_p("ESEA Open10")) == "open10"
    assert D.division_key(_p(None)) is None  # tier 1
    assert D.fits(_p(), adv)
    assert not D.fits(_p("ESEA Main"), adv)
    assert not D.fits(_p(region="EU"), adv)
    assert not D.fits(_p(), None)


def _m(mid, t1, t2, winner="faction1", status="FINISHED", when=1, demo=True, bye=False):
    side = lambda tid, name: {"faction_id": tid, "name": name, "type": "premade"}  # noqa: E731
    return {
        "match_id": mid,
        "status": status,
        "started_at": when,
        "results": {"winner": winner},
        "teams": {
            "faction1": side(*t1),
            "faction2": {"faction_id": "x", "name": "bye", "type": "bye"} if bye else side(*t2),
        },
        "demo_url": ["https://demos/x.dem.gz"] if demo else None,
        "faceit_url": f"https://www.faceit.com/{{lang}}/cs2/room/{mid}",
    }


SEASON = [
    _m("1-m1", (A, "Alpha"), (B, "Bravo"), when=10),
    _m("1-m2", (B, "Bravo"), (C, "Charlie"), winner="faction2", when=20),
    _m("1-m3", (A, "Alpha"), (C, "Charlie"), when=30, demo=False),  # a forfeit counts in the record
    _m("1-m4", (A, "Alpha"), (B, "Bravo"), status="SCHEDULED", when=40),
    _m("1-m5", (C, "Charlie"), None, when=50, bye=True),
]


def test_teams_table_and_team_rows():
    t = D.teams_table(SEASON, stored={"1-m1"})
    assert [(r["name"], r["won"], r["lost"], r["played"], r["stored"]) for r in t] == [
        ("Alpha", 2, 0, 2, 1),
        ("Charlie", 1, 1, 2, 0),
        ("Bravo", 0, 2, 2, 1),
    ]
    assert [(m["match_id"], side) for m, side in D.team_rows(SEASON, A)] == [("1-m3", "faction1"), ("1-m1", "faction1")]


class Stub:
    """FACEIT as seen on 2026-12-03: a season's list pages by 100 and answers 400 past its end."""

    def __init__(self, lists, details=None, fail_at=None):
        self.lists, self.details, self.fail_at, self.calls = lists, details or {}, fail_at, []

    def get(self, path, params=None, ttl=0.0):
        self.calls.append(path)
        params = params or {}
        if path.startswith("championships/"):
            cid = path.split("/")[1]
            off, lim = params.get("offset", 0), params.get("limit", 100)
            if self.fail_at is not None and off >= self.fail_at:
                raise FaceitError("FACEIT answered with status 400", 400)
            return {"items": self.lists.get(cid, [])[off : off + lim]}
        if path.startswith("matches/"):
            mid = path.split("/", 1)[1]
            if mid not in self.details:
                raise FaceitError("FACEIT does not know that id (404)", 404)
            return self.details[mid]
        if path == "players":
            raise FaceitError("FACEIT does not know that id (404)", 404)
        raise AssertionError(path)


def test_a_400_after_full_pages_ends_the_list():
    many = [_m(f"1-{i}", (A, "Alpha"), (B, "Bravo")) for i in range(200)]
    ms, cut = D._matches(Stub({CID: many}, fail_at=200), CID)
    assert len(ms) == 200 and cut
    ms, cut = D._matches(Stub({CID: many[:150]}), CID)
    assert len(ms) == 150 and not cut
    with pytest.raises(FaceitError):  # nothing at all: a real problem
        D._matches(Stub({CID: many}, fail_at=0), CID)


@pytest.fixture
def app(settings):
    a = App(settings)
    a.layout.ensure()
    catalog.migrate(a.layout)
    from stratmax.services import faceit as F

    F.ensure_schema(a)
    with catalog.write(a.layout) as con:
        con.execute(
            "INSERT INTO faceit_matches (match_id, faceit_match_id, competition_id, competition_name) "
            "VALUES ('m_0123456789abcdef', '1-m1', ?, 'S59 NA Advanced Central - Regular Season')",
            [CID],
        )
    return a


def test_division_view_and_pasted_playoffs(app):
    stub = Stub(
        {CID: SEASON, PLAYOFFS: [_m(P1, (A, "Alpha"), (C, "Charlie"), when=60)]},
        details={
            P1: {
                "competition_id": PLAYOFFS,
                "competition_name": "S59 NA Advanced Central - Playoffs",
                "competition_type": "championship",
                "voting": {"map": {"pick": ["de_nuke"]}},
                "detailed_results": [{"winner": "faction1"}],
            },
        },
    )
    v = D.division(app, "esea-advanced-na", client=stub)
    assert v["seasons"] == [59] and v["season"] == 59
    assert [c["name"] for c in v["championships"]] == ["S59 NA Advanced Central - Regular Season"]
    assert v["teams"][0]["name"] == "Alpha" and v["team"] is None

    with pytest.raises(ValueError, match="not ESEA Main NA"):
        D.add_link(app, "esea-main-na", f"https://www.faceit.com/en/cs2/room/{P1}", client=stub)
    assert D.add_link(app, "esea-advanced-na", f"https://www.faceit.com/en/cs2/room/{P1}", client=stub) == {
        "preset": "esea-advanced-na",
        "added": "S59 NA Advanced Central - Playoffs",
        "season": 59,
    }
    v = D.division(app, "esea-advanced-na", team="Alpha", client=stub)
    assert [c["stage"] for c in v["championships"]] == ["regular season", "playoffs"]
    rows = v["team"]["matches"]
    assert [r["opponent"] for r in rows] == ["Charlie", "Charlie", "Bravo"]
    assert rows[0]["maps"] == [{"map": "de_nuke", "won": True}] and rows[0]["stage"] == "playoffs"
    assert rows[1]["demo"] is False and rows[1]["maps"] == []
    assert rows[2]["stored_match"] == "m_0123456789abcdef"
    assert rows[2]["match_room"] == "https://www.faceit.com/en/cs2/room/1-m1"
    with pytest.raises(ValueError, match="no season 12"):
        D.division(app, "esea-advanced-na", season=12, client=stub)
    with pytest.raises(ValueError, match="not a FACEIT division"):
        D.division(app, "tier1", client=stub)


def test_target_switch(app):
    D.set_target(app, "esea-advanced-na", "Alpha", True)
    D.set_target(app, "esea-advanced-na", "Bravo", True)
    assert D._targets(app)["esea-advanced-na"]["teams"] == ["Alpha", "Bravo"]
    D.set_target(app, "esea-advanced-na", "Alpha", False)
    D.set_target(app, "esea-advanced-na", "Bravo", False)
    assert D._targets(app)["esea-advanced-na"]["teams"] == []  # the last one can go too
    with pytest.raises(ValueError):
        D.set_target(app, "esea-advanced-na", " ", True)


def test_to_download_lists_target_teams_matches_on_target_maps(app):
    nuke = {"voting": {"map": {"pick": ["de_nuke"]}}, "detailed_results": [{"winner": "faction1"}]}
    mirage = {"voting": {"map": {"pick": ["de_mirage"]}}, "detailed_results": [{"winner": "faction1"}]}
    stub = Stub({CID: SEASON}, details={"1-m1": nuke, "1-m2": mirage, "1-m3": nuke})
    assert D.to_download(app, "esea-advanced-na", client=stub)["why"] == "set target teams and maps first"
    D.set_target(app, "esea-advanced-na", "Bravo", True)
    D.set_target(app, "esea-advanced-na", "Nobody", True)
    from stratmax.services.benchpage import save_maps

    save_maps(app, "esea-advanced-na", ["nuke"], 2)
    res = D.to_download(app, "esea-advanced-na", client=stub)
    bravo, nobody = res["teams"]
    # Bravo: 1-m1 (nuke) is stored already, 1-m2 is on mirage: nothing left to download
    assert bravo["team"] == "Bravo" and bravo["found"] and bravo["matches"] == []
    assert nobody == {"team": "Nobody", "found": False, "matches": []}
    stub.lists[CID] = [*SEASON, _m("1-m6", (C, "Charlie"), (A, "Alpha"), winner="faction2", when=35)]
    stub.details["1-m6"] = nuke
    D.set_target(app, "esea-advanced-na", "Charlie", True)
    teams = {t["team"]: t for t in D.to_download(app, "esea-advanced-na", client=stub)["teams"]}
    # Charlie: 1-m3 was a forfeit (no demo), 1-m2 on mirage, 1-m6 on nuke and not stored: that one
    assert [(m["opponent"], m["match_room"]) for m in teams["Charlie"]["matches"]] == [
        ("Alpha", "https://www.faceit.com/en/cs2/room/1-m6")
    ]
