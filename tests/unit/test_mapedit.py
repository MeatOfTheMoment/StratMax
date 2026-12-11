"""Phase 9b map editor (D-104): zone files written with comments kept, saving rules and the guarded save requests."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

from stratmax.maps import zone_file as ZF
from stratmax.maps.zones import load_zone_map
from stratmax.review.server import make_app
from stratmax.services import mapedit as ME
from stratmax.services.core import App
from stratmax.settings.loader import ConfigError

REPO = Path(__file__).resolve().parents[2]
TEXT = """# Test zones.
#
# Header line two.

map: de_nuke
valid_from: 2023-09-27

# area comment
places:
  Outside:     {zone: outside,     name: Outside, area: outside}  # big place
  Lobby:       {zone: lobby,       name: Lobby, area: t_side}

# polygons comment
polygons:
  # owner's spot
  - zone: blue
    name: Blue
    within: [Outside]
    z: [-480, -150]          # on the container
    polygon: [[0, 0], [100, 0], [100, 100], [0, 100]]
"""


def _doc(text: str = TEXT) -> dict:
    d = yaml.safe_load(text)
    d["valid_from"] = str(d["valid_from"])
    return d


def test_writer_keeps_content_and_comments():
    out = ZF.render(_doc(), ZF.read_comments(TEXT), [])
    assert _doc(out) == _doc()
    for comment in (
        "# Test zones.",
        "# Header line two.",
        "# area comment",
        "# big place",
        "# polygons comment",
        "# owner's spot",
        "# on the container",
    ):
        assert comment in out


def test_writer_keeps_the_real_zone_files():
    for f in (REPO / "mapdata").glob("*/zones@*.yaml"):
        text = f.read_text(encoding="utf-8")
        assert _doc(ZF.render(_doc(text), ZF.read_comments(text), [])) == _doc(text), f


def test_comments_of_a_deleted_zone_go_with_it():
    d = _doc()
    d["polygons"] = []
    out = ZF.render(d, ZF.read_comments(TEXT), [])
    assert "on the container" not in out and "polygons: []" in out


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["polygons"][0].update(zone="Bad Id"), "lower-case"),
        (lambda d: d["polygons"][0].update(polygon=[[0, 0], [1, 1]]), "3 corners"),
        (lambda d: d["polygons"][0].update(z=[10, 0]), "height range"),
        (lambda d: d["polygons"][0].update(within=["Nowhere"]), "unknown place"),
        (lambda d: d["polygons"].append(dict(d["polygons"][0])), "two drawn zones"),
    ],
)
def test_check_refuses_zones_the_analysis_could_not_use(change, message):
    d = _doc()
    change(d)
    with pytest.raises(ConfigError, match=message):
        ZF.check(d)


@pytest.fixture
def project(tmp_path, settings):
    """A copy of the map files and config next to the empty test data folder."""
    root = tmp_path / "project"
    shutil.copytree(REPO / "config", root / "config")
    (root / "mapdata" / "de_nuke").mkdir(parents=True)
    (root / "mapdata" / "de_nuke" / "zones@2026-11-19.yaml").write_text(TEXT, encoding="utf-8")
    fixtures = (
        REPO / "tests" / "fixtures" / "mapdata" / "de_nuke"
    )  # not the repo's own map files (users draw their own)
    shutil.copy(fixtures / "jumps@2026-11-20.yaml", root / "mapdata" / "de_nuke")
    shutil.copy(fixtures / "low_contrast.yaml", root / "mapdata" / "de_nuke")
    return App(settings.model_copy(update={"project_root": root}))


def test_save_zones_makes_a_dated_file_every_match_uses(project):
    st = ME.editor_state(project, "nuke")
    doc = st["zones"]["doc"]
    doc["polygons"][0]["name"] = "Blue Box"
    doc["polygons"].insert(
        0,
        {
            "zone": "red",
            "name": "Red",
            "within": ["Outside"],
            "z": [-480, -150],
            "polygon": [[200, 0], [300, 0], [300, 100]],
        },
    )
    res = ME.save_zones(project, "nuke", doc, st["zones"]["version"])
    today = date.today().isoformat()
    assert res["file"] == f"mapdata/de_nuke/zones@{today}.yaml" and res["previous"].endswith("2026-11-19.yaml")
    mapdata = project.settings.project_root / "mapdata"
    zm = load_zone_map(mapdata, "de_nuke", date(2024, 1, 1))  # an old match uses the edit too (same valid_from)
    assert zm.version == today and [p.name for p in zm.polygons] == ["Red", "Blue Box"]
    text = (mapdata / "de_nuke" / f"zones@{today}.yaml").read_text(encoding="utf-8")
    assert "# on the container" in text and f"# Edited in the map editor on {today}." in text
    with pytest.raises(ConfigError, match="changed since"):  # the editor loaded the older version
        ME.save_zones(project, "nuke", doc, st["zones"]["version"])


def test_zone_edits_change_the_cache_key(project):
    mapdata = project.settings.project_root / "mapdata"
    before = load_zone_map(mapdata, "de_nuke").digest
    st = ME.editor_state(project, "nuke")
    st["zones"]["doc"]["places"]["Lobby"]["name"] = "T Lobby"
    ME.save_zones(project, "nuke", st["zones"]["doc"], st["zones"]["version"])
    after = load_zone_map(mapdata, "de_nuke")
    assert after.digest and after.digest != before and after.display_name("lobby") == "T Lobby"


def test_jumps_keep_drafted_numbers_unless_moved(project):
    st = ME.editor_state(project, "nuke")
    spots = st["jumps"]["spots"]
    first, second = dict(spots[0]), dict(spots[1])
    spots[0]["name"] = "Hell to Heaven"
    spots[0]["kind"] = "boost"
    spots[1]["landing"] = [spots[1]["takeoff"][0] + 100, spots[1]["takeoff"][1], spots[1]["takeoff"][2] + 50]
    ME.save_jumps(project, "nuke", spots[:2], st["jumps"]["version"])
    saved, _ = ME.load_jump_spots(project.settings.project_root / "mapdata", "de_nuke")
    assert [s["name"] for s in saved] == ["Hell to Heaven", second["name"]]
    assert saved[0]["heading"] == first["heading"] and saved[0]["gain"] == first["gain"]
    assert saved[1]["gain"] == 50 and saved[1]["heading"] == 0
    with pytest.raises(ConfigError, match="kind"):
        ME.save_jumps(project, "nuke", [dict(spots[0], kind="flying")], st["jumps"]["version"])


def test_low_contrast_spots_need_real_zones(project):
    res = ME.save_low_contrast(project, "nuke", [{"zone": "blue", "why": "dark model"}, {"zone": "blue"}])
    assert res["spots"] == 1
    path = project.settings.project_root / "mapdata" / "de_nuke" / "low_contrast.yaml"
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["spots"] == [{"zone": "blue", "why": "dark model"}]
    with pytest.raises(ConfigError, match="not a zone"):
        ME.save_low_contrast(project, "nuke", [{"zone": "nowhere"}])


def test_saving_needs_the_page_token(project):
    client = TestClient(make_app(project, token="tok"), base_url="http://127.0.0.1")
    page = client.get("/editor")
    assert page.status_code == 200 and 'data-token="tok"' in page.text
    url = "/api/editor/de_nuke/low_contrast"
    body = {"spots": [{"zone": "blue"}]}
    assert client.post(url, json=body).status_code == 403  # no token: a page elsewhere can't save
    assert client.post(url, json=body, headers={"X-StratMax-Token": "nope"}).status_code == 403
    other = {"X-StratMax-Token": "tok", "Origin": "http://evil.example"}
    assert client.post(url, json=body, headers=other).status_code == 403
    form = client.post(
        url, content="spots=x", headers={"X-StratMax-Token": "tok", "Content-Type": "application/x-www-form-urlencoded"}
    )
    assert form.status_code == 415
    ok = client.post(url, json=body, headers={"X-StratMax-Token": "tok", "Origin": "http://127.0.0.1:8765"})
    assert ok.status_code == 200 and ok.json()["spots"] == 1
    bad = client.post(url, json={"spots": [{"zone": "nowhere"}]}, headers={"X-StratMax-Token": "tok"})
    assert bad.status_code == 400 and "not a zone" in bad.json()["error"]
    assert client.get("/api/editor/de_nuke").json()["low_contrast"] == [{"zone": "blue", "why": None}]
    assert client.get("/api/editor/..%2Fsecret").status_code in (400, 404)


def test_export_then_import_round_trips_and_writes_nothing(project):
    folder = project.settings.project_root / "mapdata" / "de_nuke"
    name, text = ME.export_zones(project, "nuke")
    assert name == "stratmax-de_nuke-zones-2026-11-19.yaml" and text == TEXT
    before = sorted(f.name for f in folder.iterdir())
    res = ME.import_zones(project, "de_nuke", text)
    assert res["zones"] == 1 and res["places"] == 2 and res["doc"]["polygons"][0]["name"] == "Blue"
    assert sorted(f.name for f in folder.iterdir()) == before  # shown as unsaved changes, never saved by itself
    st = ME.editor_state(project, "nuke")
    ME.save_zones(project, "nuke", res["doc"], st["zones"]["version"])  # saving it works like any edit
    with pytest.raises(ConfigError, match="no zone file"):
        ME.export_zones(project, "mirage")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "empty"),
        ("map: de_nuke\nplaces: [unclosed", "not a readable YAML"),
        ("!!python/object/apply:os.system ['echo hi']", "not a readable YAML"),  # safe_load only
        ("just text", "not a StratMax zone file"),
        (TEXT.replace("map: de_nuke", "map: de_mirage"), "for de_mirage, not de_nuke"),
        (TEXT.replace("z: [-480, -150]", "z: [low, high]"), "cannot read"),
        ("# x\n" * 300_000, "larger than 1 MB"),
    ],
)
def test_import_refuses_files_that_are_not_zone_files(project, text, message):
    with pytest.raises(ConfigError, match=message):
        ME.import_zones(project, "nuke", text)


def test_import_and_export_requests(project):
    client = TestClient(make_app(project, token="tok"), base_url="http://127.0.0.1")
    got = client.get("/api/editor/de_nuke/zones/export")
    assert got.status_code == 200 and got.text == TEXT
    assert 'filename="stratmax-de_nuke-zones-2026-11-19.yaml"' in got.headers["content-disposition"]
    assert client.get("/api/editor/de_mirage/zones/export").status_code == 404
    url = "/api/editor/de_nuke/zones/import"
    assert client.post(url, json={"text": TEXT}).status_code == 403  # same token rules as saving
    ok = client.post(url, json={"text": TEXT}, headers={"X-StratMax-Token": "tok"})
    assert ok.status_code == 200 and ok.json()["zones"] == 1
    bad = client.post(url, json={"text": "just text"}, headers={"X-StratMax-Token": "tok"})
    assert bad.status_code == 400 and "not a StratMax zone file" in bad.json()["error"]
