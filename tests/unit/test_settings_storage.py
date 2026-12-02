"""Settings, game data files, catalog migrations and the write lock."""

from __future__ import annotations

import threading
from datetime import date
from pathlib import Path

import pytest

from stratmax.ingest.inbox import Candidate, is_candidate, scan, stable
from stratmax.settings import ConfigError, load_settings
from stratmax.settings.gamedata import load_economy_rules, load_price_table
from stratmax.storage import catalog
from stratmax.storage.layout import DataLayout
from stratmax.storage.lock import DatabaseBusy, write_lock
from stratmax.version import CATALOG_SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[2]


def test_settings_load_with_space_in_data_path(settings):
    assert "data with space" in str(settings.data_dir)
    assert settings.inbox.paths and settings.inbox.paths[0].is_absolute()


def test_invalid_setting_names_file_and_field(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "settings.yaml").write_text("inbox:\n  poll_seconds: 1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"inbox\.poll_seconds"):
        load_settings(tmp_path)


def test_unknown_setting_is_rejected(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "settings.yaml").write_text("data_dri: x\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(tmp_path)


def test_price_table_and_defindex_names():
    t = load_price_table(ROOT / "config", date(2026, 11, 18))
    assert t.price("ak47") == 2700 and t.price("vesthelm") == 1000 and t.price("helmet") == 350
    assert t.name(60) == "m4a1_silencer" and t.name(16) == "m4a1" and t.name(48) == "incendiary"
    assert t.slots["awp"] == "primary"


def test_economy_rules_have_observed_values():
    rules = load_economy_rules(ROOT / "config", date(2026, 11, 18))
    assert rules.v("round_win", "elimination") == 3250
    assert rules.v("round_loss", "ladder") == [1400, 1900, 2400, 2900, 3400]
    assert rules.v("post_round", "ct_per_t_death") == 50


def test_repeated_defindex_is_rejected(tmp_path):
    (tmp_path / "item_prices.yaml").write_text(
        "price_tables:\n  - id: x\n    valid_from: 2024-01-01\n    items:\n"
        "      a: {price: 1, defindex: 5}\n      b: {price: 2, defindex: 5}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="defindex"):
        load_price_table(tmp_path)


def test_catalog_migrates_and_reads(settings):
    layout = DataLayout(settings.data_dir)
    assert catalog.migrate(layout) == CATALOG_SCHEMA_VERSION
    assert catalog.migrate(layout) == CATALOG_SCHEMA_VERSION  # idempotent
    with catalog.write(layout) as con:
        con.execute("INSERT INTO match_scopes VALUES ('m_x', 'my_team', '', now(), 'test')")
    with catalog.read(layout) as con:
        assert con.execute("SELECT count(*) FROM match_scopes").fetchone()[0] == 1


def test_failed_write_rolls_back(settings):
    layout = DataLayout(settings.data_dir)
    catalog.migrate(layout)
    with pytest.raises(RuntimeError), catalog.write(layout) as con:
        con.execute("INSERT INTO match_scopes VALUES ('m_y', 'my_team', '', now(), 'test')")
        raise RuntimeError("boom")
    with catalog.read(layout) as con:
        assert con.execute("SELECT count(*) FROM match_scopes WHERE match_id = 'm_y'").fetchone()[0] == 0


def test_write_lock_times_out_when_held(tmp_path):
    lock = tmp_path / ".write.lock"
    held = threading.Event()
    release = threading.Event()

    def holder():
        with write_lock(lock, 5):
            held.set()
            release.wait(5)

    t = threading.Thread(target=holder)
    t.start()
    held.wait(5)
    try:
        with pytest.raises(DatabaseBusy), write_lock(lock, 0.2):
            pass
    finally:
        release.set()
        t.join()


def test_inbox_ignores_partial_downloads(tmp_path):
    for name in ("a.dem", "b.rar", "c.dem.crdownload", "d.part", "e.txt", ".hidden.dem", "f.dem.zst"):
        (tmp_path / name).write_bytes(b"x")
    found, _scanned, missing, _unknown = scan([tmp_path, tmp_path / "nope"])
    assert sorted(c.path.name for c in found) == ["a.dem", "b.rar", "f.dem.zst"]
    assert missing == [str(tmp_path / "nope")]
    assert not is_candidate(tmp_path / "x.dem.tmp")


def test_inbox_benchmark_folders(tmp_path):
    """Demos in <inbox>/benchmarks/<preset id>/ are found with their preset; other folders there are reported."""
    from stratmax.ingest.inbox import benchmark_folders

    inbox = tmp_path / "in box"
    inbox.mkdir()
    (inbox / "ours.dem").write_bytes(b"x")
    made = benchmark_folders(inbox, "benchmarks", ["esea-advanced-na", "tier1"], create=True)
    assert all(p.is_dir() for p in made.values())
    (made["esea-advanced-na"] / "adv.dem").write_bytes(b"x")
    (made["tier1"] / "t1.dem.crdownload").write_bytes(b"x")  # still downloading
    typo = inbox / "benchmarks" / "esea-advanced"
    typo.mkdir()
    (typo / "lost.dem").write_bytes(b"x")
    (inbox / "benchmarks" / "empty-folder").mkdir()
    found, _s, _m, unknown = scan([inbox], "benchmarks", ["esea-advanced-na", "tier1"])
    assert sorted((c.path.name, c.preset) for c in found) == [("adv.dem", "esea-advanced-na"), ("ours.dem", "")]
    assert unknown == [str(typo)]
    assert not benchmark_folders(tmp_path / "missing", "benchmarks", ["tier1"], create=True)["tier1"].exists()
    found, *_ = scan([inbox])  # without a benchmark folder name only the inbox itself is read
    assert [c.path.name for c in found] == ["ours.dem"]
    with_maps = benchmark_folders(inbox, "benchmarks", ["esea-advanced-na"], create=True, maps=["de_nuke", "de_mirage"])
    nuke = with_maps["esea-advanced-na"] / "nuke"
    assert nuke.is_dir() and (with_maps["esea-advanced-na"] / "mirage").is_dir()
    (nuke / "n1.dem").write_bytes(b"x")
    (with_maps["esea-advanced-na"] / "Top teams").mkdir()
    (with_maps["esea-advanced-na"] / "Top teams" / "t.dem").write_bytes(b"x")
    found, *_ = scan([inbox], "benchmarks", ["esea-advanced-na"])
    got = sorted((c.path.name, c.preset, c.folder_map) for c in found)
    assert got == [
        ("adv.dem", "esea-advanced-na", ""),
        ("n1.dem", "esea-advanced-na", "de_nuke"),
        ("ours.dem", "", ""),
        ("t.dem", "esea-advanced-na", "de_top teams"),
    ]


def test_inbox_stability_check(tmp_path):
    p = tmp_path / "a.dem"
    p.write_bytes(b"abc")
    st = p.stat()
    c = Candidate(p, st.st_size, st.st_mtime)
    assert stable(c)
    p.write_bytes(b"abcdef")
    assert not stable(c)


def test_publish_failure_keeps_the_old_tables(tmp_path, monkeypatch):
    """A table that can't be swapped in (locked by another program) puts every old table back (D-096)."""
    import polars as pl

    from stratmax.storage import parquet as P
    from stratmax.storage.layout import DataLayout

    layout = DataLayout(tmp_path).ensure()
    layout.staging.mkdir(parents=True, exist_ok=True)
    layout.trash.mkdir(parents=True, exist_ok=True)

    def stage(v):
        s = P.StagedArtifacts(layout, "m_1")
        for t in ("aaa", "bbb"):
            s.add(t, pl.DataFrame({"v": [v]}))
        return s

    def value(t):
        return pl.read_parquet(layout.match_partition(t, "m_1") / P.PART_FILE)["v"].to_list()

    P.cleanup(stage(1).publish())
    real, fails = P.os.replace, {"n": 0, "max": 99}

    def flaky(src, dst):
        if "_staging" in str(src) and str(src).endswith("bbb") and fails["n"] < fails["max"]:
            fails["n"] += 1
            raise PermissionError(5, "Access is denied")
        return real(src, dst)

    monkeypatch.setattr(P.os, "replace", flaky)
    monkeypatch.setattr(P.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError):
        stage(2).publish()
    assert value("aaa") == [1] and value("bbb") == [1]
    fails.update(n=0, max=2)  # held only for a moment: tried again
    P.cleanup(stage(3).publish())
    assert value("aaa") == [3] and value("bbb") == [3]


def test_reingest_goes_on_after_a_failed_match(settings, monkeypatch):
    from stratmax.ingest.pipeline import FileOutcome, Ingestor
    from stratmax.services import core

    def one(self, mid):
        if mid == "m_a":
            raise PermissionError(5, "Access is denied")
        return FileOutcome(mid, "reingested", mid, "")

    monkeypatch.setattr(Ingestor, "reingest_match", one)
    monkeypatch.setattr(core, "outdated_matches", lambda *a: ["m_a", "m_b"])
    res = core.reingest(core.App(settings))
    assert [r["status"] for r in res] == ["failed", "reingested"] and "old data was kept" in res[0]["message"]
