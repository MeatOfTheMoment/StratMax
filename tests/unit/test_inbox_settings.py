"""Changing the inbox folder from StratMax (D-068): text edit of settings.yaml that keeps comments."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from stratmax.services.core import App, change_inbox, inbox_folders
from stratmax.settings import load_settings
from stratmax.settings.editor import replace_inbox_paths

ROOT = Path(__file__).resolve().parents[2]

SAMPLE = """# top comment
data_dir: data
inbox:
  # Folders StratMax watches.
  paths:
    - ~/Downloads/cs2-demos
  # How often (seconds).
  poll_seconds: 30
storage:
  lock_timeout_seconds: 10
"""


def test_replace_keeps_comments_and_quotes_paths():
    out = replace_inbox_paths(SAMPLE, [r"D:\My Demos\it's here", r"E:\cs2"])
    assert "# Folders StratMax watches." in out and "# How often (seconds)." in out and "# top comment" in out
    data = yaml.safe_load(out)
    assert data["inbox"]["paths"] == [r"D:\My Demos\it's here", r"E:\cs2"]
    assert data["inbox"]["poll_seconds"] == 30 and data["storage"]["lock_timeout_seconds"] == 10
    empty = yaml.safe_load(replace_inbox_paths(SAMPLE, []))
    assert empty["inbox"]["paths"] == []
    crlf = replace_inbox_paths(SAMPLE.replace("\n", "\r\n"), ["C:/x"])
    assert "- 'C:/x'\r\n" in crlf and yaml.safe_load(crlf)["inbox"]["paths"] == ["C:/x"]


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A copy of the project's config in a temp folder, so the real settings.yaml is never changed."""
    root = tmp_path / "proj with space"
    shutil.copytree(ROOT / "config", root / "config")
    monkeypatch.setenv("STRATMAX_DATA_DIR", str(tmp_path / "data"))
    return root


def test_set_add_remove_inbox(project, tmp_path):
    app = App(load_settings(project))
    target = tmp_path / "My Demos"
    with pytest.raises(ValueError, match="does not exist"):
        change_inbox(app, str(target), "set")
    res = change_inbox(app, f'"{target}"', "set", create=True)  # quotes from a dragged path are fine
    assert target.is_dir() and res["folders"] == [str(target.resolve())]
    app = App(load_settings(project))
    assert [f["path"] for f in inbox_folders(app)["folders"]] == [str(target.resolve())]
    other = tmp_path / "second"
    other.mkdir()
    change_inbox(app, str(other), "add")
    app = App(load_settings(project))
    assert len(app.settings.inbox.paths) == 2
    change_inbox(app, str(target), "remove")
    assert [str(p) for p in App(load_settings(project)).settings.inbox.paths] == [str(other.resolve())]
    text = (project / "config" / "settings.yaml").read_text(encoding="utf-8")
    assert "# Folders StratMax watches" in text  # the file's comments survive


def test_inbox_refuses_bad_folders(project, tmp_path):
    app = App(load_settings(project))
    with pytest.raises(ValueError, match="full path"):
        change_inbox(app, "relative\\folder", "set")
    f = tmp_path / "file.txt"
    f.write_text("x")
    with pytest.raises(ValueError, match="is a file"):
        change_inbox(app, str(f), "set")
    with pytest.raises(ValueError, match="data folder"):
        change_inbox(app, str(tmp_path / "data" / "incoming"), "set", create=True)


def test_replace_inbox_value_keeps_comment():
    text = SAMPLE.replace(
        "  poll_seconds: 30\n", "  poll_seconds: 30\n  default_match_type: unknown  # new downloads\n"
    )
    from stratmax.settings.editor import replace_inbox_value

    out = replace_inbox_value(text.replace("\n", "\r\n"), "default_match_type", "official")
    assert "  default_match_type: official  # new downloads\r\n" in out
    assert yaml.safe_load(out)["inbox"]["default_match_type"] == "official"


def test_inbox_default_match_type(project, tmp_path):
    from stratmax.services.core import set_inbox_match_type

    app = App(load_settings(project))
    change_inbox(app, str(tmp_path / "inbox"), "set", create=True)  # never touch the owner's real inbox
    app = App(load_settings(project))
    set_inbox_match_type(app, "official")
    app = App(load_settings(project))
    assert app.settings.inbox.default_match_type == "official"
    shown = inbox_folders(app)
    assert shown["default_match_type"] == "official"
    bench = {b["preset"]: b for b in shown["folders"][0]["benchmark_folders"]}
    assert "esea-advanced-na" in bench and bench["esea-advanced-na"]["exists"]
    assert Path(bench["tier1"]["path"]) == (tmp_path / "inbox" / "benchmarks" / "tier1").resolve()
    with pytest.raises(ValueError, match="unknown match type"):
        set_inbox_match_type(app, "ranked")
    text = (project / "config" / "settings.yaml").read_text(encoding="utf-8")
    assert "# Folders StratMax watches" in text and "default_scopes: []" in text


def test_set_several_match_types(project):
    from stratmax.services.core import pick_matches, set_match_types
    from stratmax.storage import catalog

    app = App(load_settings(project))
    catalog.migrate(app.layout, app.timeout)
    with catalog.write(app.layout, app.timeout) as con:
        for mid, mt in (("m_aaa1", "unknown"), ("m_bbb2", None), ("m_ccc3", "scrim"), ("m_ddd4", "official")):
            con.execute(
                "INSERT INTO matches (match_id, map_name, match_type, team_a_name, team_b_name, score_a, score_b) "
                "VALUES (?, 'de_nuke', ?, 'A', 'B', 13, 7)",
                [mid, mt],
            )
    assert [m["match_id"] for m in pick_matches(app, ["unknown"])] == ["m_aaa1", "m_bbb2"]
    assert [m["match_id"] for m in pick_matches(app, ["m_ccc", "unknown", "m_aaa1"])] == ["m_ccc3", "m_aaa1", "m_bbb2"]
    res = set_match_types(app, ["unknown", "m_ddd4"], "official")
    assert res["changed"] == ["m_aaa1", "m_bbb2"] and res["unchanged"] == ["m_ddd4"]
    assert pick_matches(app, ["unknown"]) == []
    assert set_match_types(app, ["unknown"], "scrim")["matches"] == []
    with pytest.raises(ValueError, match="unknown match type"):
        set_match_types(app, ["m_ccc3"], "ranked")
    from stratmax.services.core import NotFound

    with pytest.raises(NotFound):
        pick_matches(app, ["m_zzz"])


def test_tag_several_matches(project):
    from stratmax.services.core import tag_matches
    from stratmax.storage import catalog

    app = App(load_settings(project))
    catalog.migrate(app.layout, app.timeout)
    with catalog.write(app.layout, app.timeout) as con:
        for mid in ("m_aaa1", "m_bbb2"):
            con.execute(
                "INSERT INTO matches (match_id, map_name, team_a_name, team_b_name, score_a, score_b) "
                "VALUES (?, 'de_nuke', 'A', 'B', 13, 7)",
                [mid],
            )
    with pytest.raises(ValueError, match="benchmark preset"):
        tag_matches(app, ["m_aaa1"], "benchmark", "esea-advanced")  # typo in the preset id
    with pytest.raises(ValueError, match="unknown scope"):
        tag_matches(app, ["m_aaa1"], "benchmarks")
    res = tag_matches(app, ["m_aaa", "m_bbb2"], "benchmark", "esea-advanced-na")
    assert [m["match_id"] for m in res["tagged"]] == ["m_aaa1", "m_bbb2"] and res["refused_own_team"] == []
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute("SELECT match_id, scope, preset_id FROM match_scopes ORDER BY match_id").fetchall()
    assert rows == [("m_aaa1", "benchmark", "esea-advanced-na"), ("m_bbb2", "benchmark", "esea-advanced-na")]


def test_benchmark_folder_detected_for_menu_add(project, tmp_path):
    from stratmax.ingest.pipeline import ScopeTag
    from stratmax.services.core import benchmark_preset_for, ingest_paths

    app = App(load_settings(project))
    change_inbox(app, str(tmp_path / "inbox"), "set", create=True)
    app = App(load_settings(project))
    inbox_folders(app)  # makes the folders
    adv = tmp_path / "inbox" / "benchmarks" / "esea-advanced-na"
    assert benchmark_preset_for(app, adv) == "esea-advanced-na"
    assert benchmark_preset_for(app, adv / "nuke" / "x.dem") == "esea-advanced-na"
    assert benchmark_preset_for(app, tmp_path / "inbox" / "benchmarks") is None
    assert benchmark_preset_for(app, tmp_path / "inbox") is None
    assert benchmark_preset_for(app, tmp_path / "elsewhere") is None
    with pytest.raises(ValueError, match="benchmark preset"):
        ingest_paths(app, [adv], [ScopeTag("benchmark", "esea-advanced")])  # typo in the preset id
