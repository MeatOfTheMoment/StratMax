"""Safe unpacking: refused archives, limits, nesting and output naming (no real demos needed)."""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import stat
import zipfile
from compression import zstd

import pytest

from stratmax.ingest.unpack import (
    DEM_MAGIC,
    LimitExceeded,
    Limits,
    Unpacker,
    UnsafeArchive,
    UnsupportedFile,
    check_member_name,
    safe_output_name,
    sniff,
)

FAKE_DEM = DEM_MAGIC + b"\x00" * 1000


DEFAULT_LIMITS = Limits()


def unpack(tmp_path, archive, limits=DEFAULT_LIMITS):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return Unpacker(limits, work, rar_tool=None).unpack(archive)


def make_zip(path, entries):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries:
            if isinstance(name, zipfile.ZipInfo):
                zf.writestr(name, data)
            else:
                zf.writestr(name, data)
    return path


@pytest.mark.parametrize(
    "name",
    [
        "../evil.dem",
        "a/../../evil.dem",
        "/abs.dem",
        "C:/windows/evil.dem",
        "c:evil.dem",
        "\\\\server\\share\\x.dem",
        "folder\\..\\..\\x.dem",
        "CON.dem",
        "nul",
        "com1.txt",
        "x.dem.",
        "x.dem ",
        "file.dem:stream",
        "",
        "a\x00b.dem",
    ],
)
def test_unsafe_names_are_refused(name):
    with pytest.raises(UnsafeArchive):
        check_member_name(name)


@pytest.mark.parametrize("name,expected", [("a/b/c.dem", "a/b/c.dem"), ("./x.dem", "x.dem"), ("d\\e.dem", "d/e.dem")])
def test_safe_names_are_normalized(name, expected):
    assert check_member_name(name) == expected


def test_output_names_never_use_archive_paths():
    assert safe_output_name(3, "deep/dir/My Demo (1).dem") == "03_My_Demo_1_.dem"
    assert "/" not in safe_output_name(1, "a/b/../c.dem")


def test_sniff_uses_content_not_extension(tmp_path):
    p = tmp_path / "looks_like.zip"
    p.write_bytes(FAKE_DEM)
    assert sniff(p) == "dem"
    q = tmp_path / "x.dem"
    q.write_bytes(b"MZ not a demo")
    with pytest.raises(UnsupportedFile):
        sniff(q)


@pytest.mark.parametrize(
    "opener,suffix", [(gzip.compress, ".gz"), (bz2.compress, ".bz2"), (lzma.compress, ".xz"), (zstd.compress, ".zst")]
)
def test_single_compressed_demo(tmp_path, opener, suffix):
    p = tmp_path / f"match.dem{suffix}"
    p.write_bytes(opener(FAKE_DEM))
    res = unpack(tmp_path, p)
    assert len(res.demos) == 1
    assert res.demos[0].original_name == "match.dem"
    assert res.demos[0].path.read_bytes() == FAKE_DEM


def test_zip_keeps_only_demos(tmp_path):
    z = make_zip(tmp_path / "a.zip", [("maps/m1.dem", FAKE_DEM), ("readme.txt", b"hi"), ("m2.dem", FAKE_DEM)])
    res = unpack(tmp_path, z)
    assert sorted(d.original_name for d in res.demos) == ["m1.dem", "m2.dem"]
    assert "readme.txt" in res.skipped
    assert all(d.path.parent == tmp_path / "work" for d in res.demos)


def test_zip_slip_is_refused(tmp_path):
    z = make_zip(tmp_path / "slip.zip", [("ok.dem", FAKE_DEM), ("../../evil.dem", FAKE_DEM)])
    with pytest.raises(UnsafeArchive):
        unpack(tmp_path, z)
    assert not (tmp_path / "evil.dem").exists()


def test_zip_symlink_is_refused(tmp_path):
    info = zipfile.ZipInfo("link.dem")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    z = make_zip(tmp_path / "link.zip", [(info, "/etc/passwd")])
    with pytest.raises(UnsafeArchive, match="link"):
        unpack(tmp_path, z)


def test_zip_encrypted_entry_is_refused(tmp_path):
    z = make_zip(tmp_path / "enc.zip", [("a.dem", FAKE_DEM)])
    data = bytearray(z.read_bytes())
    # Set the "encrypted" flag in the local header and the central directory entry.
    data[6] |= 0x01
    cd = data.rfind(b"PK\x01\x02")
    data[cd + 8] |= 0x01
    z.write_bytes(bytes(data))
    with pytest.raises(UnsafeArchive, match="encrypted"):
        unpack(tmp_path, z)


def test_size_limit_counts_real_bytes(tmp_path):
    z = make_zip(tmp_path / "big.zip", [("a.dem", FAKE_DEM + b"\x00" * 5000)])
    with pytest.raises(LimitExceeded):
        unpack(tmp_path, z, Limits(max_total_bytes=2000, max_entries=10, max_nesting=1))
    assert list((tmp_path / "work").iterdir()) == []


def test_gzip_bomb_is_capped(tmp_path):
    p = tmp_path / "bomb.dem.gz"
    p.write_bytes(gzip.compress(DEM_MAGIC + b"\x00" * 3_000_000))
    with pytest.raises(LimitExceeded):
        unpack(tmp_path, p, Limits(max_total_bytes=1_000_000, max_entries=10, max_nesting=1))


def test_entry_limit(tmp_path):
    z = make_zip(tmp_path / "many.zip", [(f"{i}.dem", FAKE_DEM) for i in range(5)])
    with pytest.raises(LimitExceeded):
        unpack(tmp_path, z, Limits(max_total_bytes=10**9, max_entries=3, max_nesting=1))


def test_nested_archive_one_level(tmp_path):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("inner.dem", FAKE_DEM)
    p = tmp_path / "outer.zip.gz"
    p.write_bytes(gzip.compress(inner.getvalue()))
    res = unpack(tmp_path, p)
    assert [d.original_name for d in res.demos] == ["inner.dem"]


def test_nesting_deeper_than_limit_is_skipped(tmp_path):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("inner.dem.gz", gzip.compress(FAKE_DEM))
    z = make_zip(tmp_path / "outer.zip", [("inner.zip", inner.getvalue())])
    res = unpack(tmp_path, z, Limits(max_total_bytes=10**9, max_entries=10, max_nesting=1))
    assert res.demos == []
    assert any("deeper than max_nesting" in s for s in res.skipped)


def test_rar_without_tool_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr("stratmax.ingest.unpack.default_rar_tool", lambda: None)
    p = tmp_path / "x.rar"
    p.write_bytes(b"Rar!\x1a\x07\x01\x00" + b"\x00" * 64)
    with pytest.raises(UnsupportedFile, match="rar"):
        unpack(tmp_path, p)
