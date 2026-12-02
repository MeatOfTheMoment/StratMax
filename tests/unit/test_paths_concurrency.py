"""Paths the user gives to ingest (D-056) and parallel requests in one process (D-055)."""

from __future__ import annotations

import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import polars as pl
import pytest

from stratmax.ingest.paths import expand_input
from stratmax.ingest.unpack import Limits, Unpacker, UnsupportedFile
from stratmax.storage import catalog, parquet
from stratmax.storage.layout import DataLayout


def test_hidden_ending_is_found(tmp_path: Path):
    (tmp_path / "match.dem.zst").write_bytes(b"x")
    items, err = expand_input(tmp_path / "match.dem")
    assert err is None and items[0].path.name == "match.dem.zst" and "hides" in items[0].note


def test_two_hidden_endings_are_ambiguous(tmp_path: Path):
    (tmp_path / "m.dem.zst").write_bytes(b"x")
    (tmp_path / "m.dem.zip").write_bytes(b"x")
    items, err = expand_input(tmp_path / "m.dem")
    assert not items and "several" in err


def test_folder_takes_demos_inside(tmp_path: Path):
    folder = tmp_path / "match.dem"  # 7-Zip "extract to folder" names the folder like the file
    folder.mkdir()
    (folder / "match.dem").write_bytes(b"x")
    (folder / "readme.txt").write_bytes(b"x")
    (folder / "half.dem.crdownload").write_bytes(b"x")
    items, err = expand_input(folder)
    assert err is None and [i.path.name for i in items] == ["match.dem"]
    (tmp_path / "empty").mkdir()
    assert "no demo files" in expand_input(tmp_path / "empty")[1]


def test_folder_reads_subfolders(tmp_path: Path):
    top = tmp_path / "Advanced demos"
    for m in ("nuke", "mirage"):
        (top / m).mkdir(parents=True)
        for i in (1, 2):
            (top / m / f"{m}-{i}.zip").write_bytes(b"x")
    (top / "mirage" / "notes.txt").write_bytes(b"x")
    (top / ".hidden").mkdir()
    (top / ".hidden" / "x.dem").write_bytes(b"x")
    deep = top / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    (deep / "too-deep.dem").write_bytes(b"x")
    (top / "a" / "b" / "c" / "ok.dem").write_bytes(b"x")
    items, err = expand_input(top)
    assert err is None
    assert [i.path.name for i in items] == ["ok.dem", "mirage-1.zip", "mirage-2.zip", "nuke-1.zip", "nuke-2.zip"]
    assert items[-1].note == "found in the folder " + str(Path("Advanced demos") / "nuke")


def test_plain_and_missing_paths_pass_through(tmp_path: Path):
    items, err = expand_input(tmp_path / "nothing.dem")
    assert err is None and items[0].path.name == "nothing.dem" and items[0].note is None


def test_unsupported_zip_method_is_a_clear_refusal(tmp_path: Path, monkeypatch):
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("a.dem", b"PBDEMS2\x00" + b"0" * 64)

    def refuse(*_a, **_k):
        raise NotImplementedError("That compression method is not supported")

    monkeypatch.setattr(zipfile.ZipFile, "open", refuse)
    work = tmp_path / "w"
    work.mkdir()
    with pytest.raises(UnsupportedFile, match="compression method"):
        Unpacker(Limits(), work).unpack(z)


def test_parallel_parquet_queries(tmp_path: Path):
    p = tmp_path / "t.parquet"
    pl.DataFrame({"a": list(range(1000))}).write_parquet(p)
    sql = f"SELECT sum(a) AS s FROM read_parquet('{p.as_posix()}')"
    with ThreadPoolExecutor(8) as ex:
        sums = list(ex.map(lambda _: parquet.query(sql)["s"][0], range(32)))
    assert sums == [499500] * 32


def test_parallel_reads_and_writes_in_one_process(settings):
    layout = DataLayout(settings.data_dir).ensure()
    catalog.migrate(layout, 10)
    errors: list[BaseException] = []

    def reader(_):
        with catalog.read(layout, 30) as con:
            return con.execute("SELECT count(*) FROM schema_meta").fetchone()[0]

    def writer(i):
        with catalog.write(layout, 30) as con:
            con.execute("INSERT OR REPLACE INTO schema_meta VALUES (?, ?)", [f"test_{i}", "x"])

    def job(i):
        try:
            return writer(i) if i % 4 == 0 else reader(i)
        except BaseException as exc:
            errors.append(exc)

    with ThreadPoolExecutor(8) as ex:
        list(ex.map(job, range(40)))
    assert not errors
