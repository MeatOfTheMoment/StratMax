"""Phase 12c: an installed copy keeps the user's things apart from the program (D-117)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from stratmax.settings import load_settings
from stratmax.settings.home import INSTALLED_MARKER, installed_home, prepare_home

ROOT = Path(__file__).resolve().parents[2]


def program(tmp_path: Path) -> Path:
    """A fake installed program folder: config, mapdata and the marker."""
    prog = tmp_path / "Programs" / "StratMax"
    shutil.copytree(ROOT / "config", prog / "config", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "mapdata", prog / "mapdata")
    (prog / "pyproject.toml").write_text("[project]\nname='stratmax'\n", encoding="utf-8")
    (prog / INSTALLED_MARKER).write_text(json.dumps({"version": "test"}), encoding="utf-8")
    return prog


def test_a_source_checkout_keeps_everything_in_the_project(settings):
    assert (
        not settings.installed and settings.config_dir == ROOT / "config" and settings.mapdata_dir == ROOT / "mapdata"
    )


def test_installed_copy_uses_the_users_stratmax_folder(tmp_path, monkeypatch):
    prog, home = program(tmp_path), tmp_path / "My StratMax"
    monkeypatch.setenv("STRATMAX_DATA_DIR", str(home))
    s = load_settings(prog)
    assert s.installed and s.data_dir == home and s.config_dir == home / "config" and s.mapdata_dir == home / "mapdata"
    assert (home / "config" / "my_team.yaml").is_file() and (home / "mapdata" / "de_nuke").is_dir()
    # the user's own files survive an update; shipped game data is refreshed
    (home / "config" / "my_team.yaml").write_text(
        "# mine\n" + (prog / "config" / "my_team.yaml").read_text(), encoding="utf-8"
    )
    (home / "config" / "item_prices.yaml").write_text("# stale\n", encoding="utf-8")
    edited = next((home / "mapdata" / "de_nuke").glob("zones@*.yaml"))
    edited.write_text(edited.read_text(encoding="utf-8") + "\n# my edit\n", encoding="utf-8")
    rep = prepare_home(prog, home)
    assert "config/item_prices.yaml" in rep["refreshed"]
    assert (home / "config" / "item_prices.yaml").read_bytes() == (prog / "config" / "item_prices.yaml").read_bytes()
    assert (home / "config" / "my_team.yaml").read_text(encoding="utf-8").startswith("# mine")
    assert edited.read_text(encoding="utf-8").endswith("# my edit\n")
    # a new map file shipped by an update is added
    (prog / "mapdata" / "de_mirage").mkdir(exist_ok=True)
    (prog / "mapdata" / "de_mirage" / "zones@2030-01-01.yaml").write_text("x: 1\n", encoding="utf-8")
    assert "mapdata/de_mirage/zones@2030-01-01.yaml" in prepare_home(prog, home)["added"]


def test_the_folder_picked_at_install_is_remembered(tmp_path, monkeypatch):
    monkeypatch.delenv("STRATMAX_DATA_DIR", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert installed_home() == tmp_path / "Local" / "StratMax"  # the default
    loc = tmp_path / "Roaming" / "StratMax" / "location.json"
    loc.parent.mkdir(parents=True)
    loc.write_text(json.dumps({"data_dir": str(tmp_path / "D" / "CS2 data")}), encoding="utf-8")
    assert installed_home() == tmp_path / "D" / "CS2 data"


def test_a_new_installed_copy_asks_for_the_team_first(tmp_path, monkeypatch):
    from stratmax.services.core import App
    from stratmax.services.overview import first_run

    prog, home = program(tmp_path), tmp_path / "Fresh"
    monkeypatch.setenv("STRATMAX_DATA_DIR", str(home))
    app = App(load_settings(prog))
    assert [a["link"] for a in first_run(app)][:1] == ["/setup?o=team"]
    from stratmax.services.app_actions import save_team_settings

    save_team_settings(app, {"region": "EU"})  # the user's own my_team.yaml now differs from the shipped one
    assert "/setup?o=team" not in [a["link"] for a in first_run(app)]
    assert (prog / "config" / "my_team.yaml").read_text(encoding="utf-8").count("region: NA") == 1  # program untouched
