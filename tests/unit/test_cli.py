"""The command line starts cleanly with no arguments, offers a menu, and never hangs without input."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from stratmax.cli.app import app

ROOT = Path(__file__).resolve().parents[2]


def test_no_command_shows_overview_then_menu_and_quits(settings):
    res = CliRunner().invoke(app, [], input="q\n")
    assert res.exit_code == 0, res.output
    assert "Stored matches: 0" in res.output
    assert "What would you like to do?" in res.output
    assert "Bye." in res.output


def test_menu_runs_actions_and_survives_bad_input(settings):
    # 1 = Demos and inbox: 5 list, 6 show (unknown id), 99 doesn't exist, b back;
    # "hello" is no category; 5.1 = setup check
    res = CliRunner().invoke(app, [], input="1\n5\n6\nm_nope\n99\nb\nhello\n5.1\nq\n")
    assert res.exit_code == 0, res.output
    assert "0 match(es)" in res.output  # 1.5: list
    assert "Problem: no match with id" in res.output  # 1.6 with an unknown id keeps the menu open
    assert "Please type an option number" in res.output  # 99 in a category
    assert "Please type a category number" in res.output  # hello in the main menu
    assert "config" in res.output  # 5.1: setup check via a shortcut
    assert "Bye." in res.output


def test_menu_categories_list_every_option(settings):
    from stratmax.cli.app import MENU_CATEGORIES

    res = CliRunner().invoke(app, [], input="1\nb\n2\nb\n3\nb\n4\nb\n5\nq\n")
    assert res.exit_code == 0, res.output
    for n, (title, items) in enumerate(MENU_CATEGORIES, start=1):
        assert f"{title}:" in res.output
        for i, (label, action) in enumerate(items, start=1):
            assert f" {n}.{i}" in res.output and label in res.output and callable(action)
    # every option is reachable (24 + 2 in 4a + 4 in 4b + 7 in 4c + 2 in 5a + 1 in 5b + 2 in 5c)
    assert sum(len(items) for _, items in MENU_CATEGORIES) == 49


def test_menu_ends_cleanly_without_input(settings):
    res = CliRunner().invoke(app, [], input="")
    assert res.exit_code == 0, res.output
    assert "No keyboard input is available" in res.output
    res = CliRunner().invoke(app, [], input="2\n")  # input ends inside a category
    assert res.exit_code == 0 and "No keyboard input is available" in res.output


def test_menu_add_demo_reports_missing_file(settings, tmp_path):
    res = CliRunner().invoke(app, [], input=f'1\n1\n"{tmp_path / "missing.dem"}"\n\n\nq\n')
    assert res.exit_code == 0, res.output
    assert "was not found" in res.output


def test_doctor_and_empty_list(settings):
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    res = runner.invoke(app, ["demos", "list", "--json"])
    assert res.exit_code == 0 and '"total": 0' in res.output


def test_python_dash_m_runs_without_hanging(settings):
    env = {**os.environ, "STRATMAX_DATA_DIR": str(settings.data_dir), "STRATMAX_NO_NEW_WINDOW": "1"}
    res = subprocess.run(
        [sys.executable, "-m", "stratmax"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    assert b"StratMax" in res.stdout and b"No keyboard input" in res.stdout


def test_without_keyboard_on_windows_it_opens_its_own_window(monkeypatch):
    import stratmax.cli.app as cli

    started = {}

    class FakeProc:
        def wait(self):
            return 0

    def fake_popen(cmd, **kw):
        started["cmd"], started["flags"], started["env"] = cmd, kw.get("creationflags"), kw.get("env")
        return FakeProc()

    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli.sys, "argv", ["stratmax"])
    monkeypatch.setattr(cli, "_stdin_is_keyboard", lambda: False)
    monkeypatch.delenv("STRATMAX_NO_NEW_WINDOW", raising=False)
    monkeypatch.delenv("STRATMAX_IN_OWN_WINDOW", raising=False)
    monkeypatch.setattr(cli.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(cli.subprocess, "CREATE_NEW_CONSOLE", 0x10, raising=False)
    monkeypatch.setattr(cli.subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x1000000, raising=False)
    assert cli._open_own_window() == 0
    assert started["cmd"][-2:] == ["-m", "stratmax"]
    assert started["flags"] & 0x10
    assert started["env"]["STRATMAX_IN_OWN_WINDOW"] == "1"


def test_no_new_window_with_keyboard_or_command_or_inside_window(monkeypatch):
    import stratmax.cli.app as cli

    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli, "_stdin_is_keyboard", lambda: True)
    monkeypatch.setattr(cli.sys, "argv", ["stratmax"])
    assert cli._open_own_window() is None
    monkeypatch.setattr(cli, "_stdin_is_keyboard", lambda: False)
    monkeypatch.setattr(cli.sys, "argv", ["stratmax", "doctor"])
    assert cli._open_own_window() is None
    monkeypatch.setattr(cli.sys, "argv", ["stratmax"])
    monkeypatch.setenv("STRATMAX_IN_OWN_WINDOW", "1")
    assert cli._open_own_window() is None
