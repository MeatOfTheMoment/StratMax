"""D-128: the original file is removed only when every demo in it is stored."""

from types import SimpleNamespace

from stratmax.ingest.originals import remove_if_stored, why_kept


def _rep(*statuses, error=None, skipped=()):
    files = [{"status": s, "match_id": f"m_{i}" if s != "failed" else None} for i, s in enumerate(statuses)]
    return {"error": error, "files": files, "skipped": list(skipped)}


def test_why_kept():
    assert why_kept(_rep("ingested")) is None
    assert why_kept(_rep("ingested", "duplicate_file", "duplicate_match", "reingested")) is None
    assert why_kept(_rep("ingested", "failed")) == "not every demo in it could be stored"
    assert why_kept(_rep(error="bad archive")) == "it could not be read"
    assert why_kept(_rep()) == "no demo was found in it"
    assert why_kept(_rep("ingested", skipped=["readme.txt"])) == "it also holds other files"
    assert why_kept({"files": [{"status": "ingested", "match_id": None}]}) == "not every demo in it could be stored"


def test_never_removes_failed_files_or_stratmax_own(tmp_path):
    layout = SimpleNamespace(root=tmp_path / "data")
    (tmp_path / "data" / "demos").mkdir(parents=True)
    own = tmp_path / "data" / "demos" / "x.dem.zst"
    own.write_bytes(b"x")
    mine = tmp_path / "a.dem"
    mine.write_bytes(b"x")
    assert remove_if_stored(layout, 1, mine, _rep("failed")).startswith("original kept")
    assert remove_if_stored(layout, 1, own, _rep("duplicate_file")) == (
        "original kept: it is inside StratMax's own data folder"
    )
    assert mine.exists() and own.exists()
