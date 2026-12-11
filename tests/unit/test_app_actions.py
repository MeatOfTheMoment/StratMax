"""Phase 12b (rest): the app's own screens - team settings, setup check, notes, inbox watching."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from stratmax.review.server import make_app
from stratmax.services import app_actions as AA
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App
from stratmax.settings import load_settings

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def own_config(tmp_path, monkeypatch):
    """A copy of the project's config/ so settings can be changed without touching the real files."""
    root = tmp_path / "proj with space"
    shutil.copytree(ROOT / "config", root / "config", ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setenv("STRATMAX_DATA_DIR", str(tmp_path / "data"))
    return App(load_settings(root))


def test_team_settings_change_only_their_lines(own_config):
    app = own_config
    path = app.settings.config_dir / "my_team.yaml"
    before = path.read_bytes()
    cur = AA.team_settings(app, {})
    assert cur["map_pool"] and cur["name"]
    res = AA.save_team_settings(
        app, {"map_pool": ["nuke", "Anubis", "de_ancient", "nuke"], "region": "EU", "aliases": ["OYH: B-team"]}
    )
    assert res["changed"] and res["map_pool"] == ["de_nuke", "de_anubis", "de_ancient"] and res["region"] == "EU"
    assert res["aliases"] == ["OYH: B-team"]  # quoted in the file, read back as written
    after = path.read_bytes()
    assert after.count(b"#") == before.count(b"#")  # every comment kept
    assert (b"\r\n" in after) == (b"\r\n" in before)  # and the line endings
    changed = [a for a, b in zip(after.splitlines(), before.splitlines(), strict=True) if a != b]
    assert len(changed) == 3  # map_pool, region, aliases
    with pytest.raises(AnalysisError):
        AA.save_team_settings(app, {"map_pool": ["not a map!"]})
    with pytest.raises(AnalysisError):
        AA.save_team_settings(app, {"min_roster_players": 9})
    assert AA.save_team_settings(app, {})["changed"] is False


def test_setup_check_and_faceit_status(settings):
    app = App(settings)
    checks = {c["check"]: c for c in AA.setup_check(app, {})["checks"]}
    assert checks["database"]["ok"] and "0 matches" in checks["database"]["detail"]
    assert {"config", "rar tool", "data folder not cloud-synced", "map files (awpy)"} <= set(checks)
    assert "api_key_set" in AA.faceit_status(app, {})


def test_notes_on_the_page_hide_private_ones_unless_asked(settings):
    from stratmax.services.myteam import MyTeamView

    app = App(settings)
    player = MyTeamView(app).entries()["name"][0]  # a roster player from the seed
    c = TestClient(make_app(app, token="tok"), base_url="http://127.0.0.1")
    h = {"x-stratmax-token": "tok"}
    add = lambda **kw: c.post("/api/tool/@notes_add", json={"player": player, **kw}, headers=h)  # noqa: E731
    assert add(category="role", text="calls mid rounds").status_code == 200
    assert add(category="mental", text="zz-private", private=True).status_code == 200
    shown = c.post("/api/tool/@notes_list", json={}, headers=h).json()["result"]
    assert [n["text"] for n in shown["notes"]] == ["calls mid rounds"] and "1 private" in shown["not_shown"]
    every = c.post("/api/tool/@notes_list", json={"show_private": True}, headers=h).json()["result"]
    assert {n["text"] for n in every["notes"]} == {"calls mid rounds", "zz-private"}
    bad = c.post("/api/tool/@notes_add", json={"player": player, "category": "zzz", "text": "x"}, headers=h)
    assert bad.status_code == 400
    assert c.post("/api/tool/@notes_list", json={}).status_code == 403
    # the AI still never sees the private one
    from stratmax.services.notes import Notes

    assert "zz-private" not in str(Notes(app).list(via_ai=True))


def test_inbox_watcher_starts_and_stops(settings):
    app = App(settings)
    w = AA.InboxWatcher(app)
    assert not w.status()["watching"]
    assert w.start()["watching"]
    assert not w.stop()["watching"]


# --- ready for any team (D-119)
def test_roster_add_many_takes_steam_ids_names_and_reports_bad_lines(own_config):
    app = own_config
    res = AA.roster_add_many(
        app,
        {
            "players": "76561190009990001, active, igl, Newcomer\n76561190009990002; benched\nnobody-like-this\n"
            "12345, active",
        },
    )
    got = {a["player"]["steamid"]: a for a in res["added"]}
    assert got["76561190009990001"]["role"] == "igl" and got["76561190009990001"]["player"]["name"] == "Newcomer"
    assert got["76561190009990002"]["status"] == "benched"
    assert [p["line"] for p in res["problems"]] == ["nobody-like-this", "12345, active"]  # no name seen, no Steam id
    roster = {r["steamid"]: r for r in res["roster_now"]}
    assert roster["76561190009990001"]["name"] == "Newcomer"
    with pytest.raises(AnalysisError):
        AA.roster_add_many(app, {"players": " \n "})


def test_divisions_come_from_presets_and_own_presets_can_be_made(own_config):
    app = own_config
    assert "ESEA Main" in AA.team_settings(app, {})["division_choices"]
    with pytest.raises(AnalysisError, match="no benchmark preset"):
        AA.save_team_settings(app, {"current_division": "Premier Plus"})
    with pytest.raises(AnalysisError, match="no benchmark preset"):
        AA.save_team_settings(app, {"region": "EU", "current_division": "ESEA Main"})  # NA presets only
    made = AA.preset_save(app, {"id": "esea-main-eu", "name": "ESEA Main EU", "division": "ESEA Main", "region": "EU"})
    assert made["created"] and any(p["id"] == "esea-main-eu" and p["region"] == "EU" for p in made["presets"])
    res = AA.save_team_settings(app, {"region": "EU", "current_division": "esea main"})
    assert res["current_division"] == "ESEA Main" and res["region"] == "EU"
    from stratmax.benchmarks.presets import load_presets, references

    refs = references(load_presets(app.settings.config_dir), "ESEA Main", None, "EU")
    assert refs["current_division"] == "esea-main-eu"
    with pytest.raises(AnalysisError):
        AA.preset_save(app, {"id": "Bad Id!"})
    with pytest.raises(AnalysisError):
        AA.preset_save(app, {"id": "no-division"})  # a division preset needs its division


def test_scouting_teams_change_and_comments_stay(own_config):
    app = own_config
    path = app.settings.config_dir / "presets" / "tier1.yaml"
    before = path.read_bytes()
    res = AA.preset_save(app, {"id": "tier1", "scouting": ["Night Owls", "Copper Foxes"]})
    assert not res["created"]
    t1 = next(p for p in res["presets"] if p["id"] == "tier1")
    assert t1["scouting"] == ["Night Owls", "Copper Foxes"] and t1["tier"] == "tier1"
    after = path.read_bytes()
    assert after.count(b"#") == before.count(b"#")
    assert AA.preset_save(app, {"id": "tier1", "scouting": []})["presets"]


def test_faceit_key_goes_to_env_only(own_config, caplog):
    app = own_config
    key = "7c54cd6c-a0d6-236a-d845-b7f433bfa259"
    env = app.settings.home / ".env"
    env.write_text("LIQUIPEDIA_API_KEY=x\nFACEIT_API_KEY=old\n", encoding="utf-8")
    with caplog.at_level("DEBUG"):
        res = AA.faceit_key(app, {"key": key})
    assert key not in str(res) and key not in caplog.text
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines == ["LIQUIPEDIA_API_KEY=x", f"FACEIT_API_KEY={key}"]
    with pytest.raises(AnalysisError):
        AA.faceit_key(app, {"key": "has spaces in it and is long enough"})


def test_menu_offers_the_new_screens_and_division_choices(own_config):
    client = TestClient(make_app(own_config, token="tok"), base_url="http://127.0.0.1")
    menu = client.get("/api/menu").json()
    tools = {t["name"]: t for s in menu["sections"] for o in s["options"] for t in o["tools"]}
    assert {"@roster_add_many", "@preset_save", "@presets_overview", "@connection_key"} <= set(tools)
    assert "ESEA Main" in tools["@save_team_settings"]["schema"]["properties"]["current_division"]["enum"]
