"""D-131: the Overview's Next step card and the Benchmarks page's cards (a tiny catalog, no demos)."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from stratmax.review.server import make_app
from stratmax.services import benchpage as BP
from stratmax.services import setup_steps as SS
from stratmax.services.core import App
from stratmax.storage import catalog


@pytest.fixture
def app(settings, tmp_path, monkeypatch):
    monkeypatch.delenv("FACEIT_API_KEY", raising=False)
    monkeypatch.setattr(SS, "claude_connected", lambda: False)  # never the owner's own Claude config
    settings.inbox.paths = [tmp_path / "no inbox yet"]
    a = App(settings)
    a.layout.ensure()
    catalog.migrate(a.layout)
    return a


def test_next_step_moves_on_and_can_be_skipped(app, tmp_path, monkeypatch):
    todo = {"text": "Add your players", "link": "/teams?o=roster", "action": "Add your players"}
    monkeypatch.setattr(SS, "_team_step", lambda _app: todo)
    n = SS.next_step(app)
    assert n["total"] == 7 and n["step"]["id"] == "team" and not n["step"]["can_skip"]  # the first step stays
    monkeypatch.setattr(SS, "_team_step", lambda _app: None)  # the test team has its players
    assert SS.next_step(app)["step"]["id"] == "faceit_key"
    n = SS.skip(app, "faceit_key")
    assert n["step"]["id"] == "inbox"
    assert [s["skipped"] for s in n["steps"]][:2] == [False, True]
    (tmp_path / "no inbox yet").mkdir()
    assert SS.next_step(app)["step"]["id"] == "demos"
    monkeypatch.setattr(SS, "_own_matches", lambda _app: 3)
    # FACEIT sync needs the key (skipped): it is not asked for; benchmarks have no demos yet
    st = SS.next_step(app)["step"]
    assert st["id"] == "benchmarks" and st["link"].startswith("/benchmarks?preset=")
    assert SS.skip(app, "faceit_key", undo=True)["step"]["id"] == "faceit_key"
    with pytest.raises(ValueError):
        SS.skip(app, "nope")


def test_claude_config_is_read_for_the_server_name_only(tmp_path):
    f = tmp_path / "claude.json"
    assert not SS._has_server(f)
    f.write_text(json.dumps({"mcpServers": {"other": {}}}), encoding="utf-8")
    assert not SS._has_server(f)
    f.write_text(json.dumps({"mcpServers": {"stratmax": {"command": "uv"}}}), encoding="utf-8")
    assert SS._has_server(f)
    f.write_text("not json", encoding="utf-8")
    assert not SS._has_server(f)


def test_benchmarks_page_and_its_targets(app):
    d = BP.page(app)
    assert d["preset"]["your_reference"] == "target division"  # the team's target division is shown first
    assert [x["id"] for x in d["presets"]][-1] == "tier1"  # lowest level first, tier 1 last
    pid = d["preset"]["id"]
    assert d["preset"]["faceit_division"] and d["targets"]["teams"] == []
    BP.save_maps(app, pid, ["nuke", "de_ancient"], 3)
    BP.save_teams(app, pid, ["Alpha", " ", "Bravo", "Alpha"])
    d = BP.page(app, pid)
    assert d["targets"] == {"teams": ["Alpha", "Bravo"], "maps": ["de_ancient", "de_nuke"], "per_team_per_map": 3}
    assert {r["missing"] for r in d["want"]["by_team_and_map"]} == {3}
    assert d["want"]["missing_maps"] == 12
    BP.save_maps(app, pid, [], 3)  # every map off: the targets keep their teams
    assert BP.page(app, pid)["targets"]["maps"] == []
    with pytest.raises(ValueError):
        BP.save_maps(app, pid, ["nuke"], 0)
    with pytest.raises(ValueError):
        BP.page(app, "nope")
    tier1 = BP.page(app, "tier1")
    assert not tier1["preset"]["faceit_division"]


def test_pages_endpoints(app):
    c = TestClient(make_app(app, token="tok"), base_url="http://127.0.0.1")
    h = {"x-stratmax-token": "tok"}
    assert c.get("/api/setup/next").json()["step"]["id"] == "faceit_key"  # the test team has its players
    assert c.post("/api/setup/skip", json={"step": "claude"}).status_code == 403
    assert c.post("/api/setup/skip", json={"step": "claude"}, headers=h).status_code == 200
    page = c.get("/api/benchmarks/page").json()
    pid = page["preset"]["id"]
    assert c.post(
        "/api/benchmarks/maps", json={"preset": pid, "maps": ["nuke"], "per_team_per_map": 2}, headers=h
    ).json()["maps"] == ["de_nuke"]
    assert c.post("/api/benchmarks/maps", json={"preset": pid, "maps": "nuke"}, headers=h).status_code == 400
    assert c.get("/api/benchmarks/download", params={"preset": pid}).json()["configured"] is False  # no key
    assert c.post("/api/benchmarks/refresh", json={"preset": pid}, headers=h).json()["presets"][0]["preset"] == pid
